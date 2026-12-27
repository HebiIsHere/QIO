# -*- coding: utf-8 -*-
"""Phase 3C R3 closeout: logical answer metadata persistence + read/restore.

Covered with real production save_normal_answer / TurnOrchestrator.persist /
AnswerSegmentStore.stage / topic_recovery.retry_topic_answer and a temp SQLite DB:
* multi-segment saved metadata in messages.raw['answer_segments'] (identity /
  order / status / topic / tool_call_ids / exact Python str ranges, NO body copy);
* answered answer_segments row keeps metadata-only segments_json and clears content;
* read_answer_segments rebuilds identical segments/body from the saved formal row;
* complete/stopped/failed/interrupted/paused business delivery status preserved
  separately from staging status 'answered';
* CJK / emoji / Markdown blank lines / consecutive newlines exact offsets;
* one logical answer => one formal assistant row, one memory transcript, next-round
  short-term history reads one merged answer; repeated save/persist idempotent;
* old message without metadata remains a single legacy segment;
* explicit recovery of a staged delivered partial (no topic_recovery record): visible
  in listing, restored through existing retry-answer entry as non-complete without
  any model/tool call, idempotent, no duplicate formal message.
"""
from __future__ import annotations

import hashlib
import json
from types import SimpleNamespace

import httpx
import pytest
from fastapi import FastAPI

from agent.api.bus import EventBus
from agent.api.recovery_routes import build_router
from agent.config import Settings
from agent.core.answer_segments import join_answer_segments
from agent.core.turn import short_turn_id
from agent.credentials.store import MemoryKeyring
from agent.services import topic_recovery
from agent.services.answer_segments import (
    AnswerSegmentStore,
    build_saved_answer_metadata,
    read_answer_segments,
)
from agent.services.app import AppContext
from agent.services.turn_orchestrator import TurnOrchestrator, _Plan
from agent.storage.db import connect
from agent.storage.migrate import apply_migrations

TURN = 'turn_p3c_b_metadata_closeout'
PRIMARY = f'ans_{short_turn_id(TURN)}'


@pytest.fixture()
def app(tmp_path):
    conn = connect(tmp_path / 'p3c_b_metadata_closeout.db')
    apply_migrations(conn)
    ctx = AppContext(Settings(data_dir=tmp_path), conn, EventBus())
    ctx.credentials._kr = MemoryKeyring()
    return ctx


class _Trace:
    def __init__(self) -> None:
        self.writes: list[tuple] = []

    def write(self, key, value) -> None:  # noqa: ANN001
        self.writes.append((key, value))

    def values(self, key: str) -> list:
        return [v for k, v in self.writes if k == key]


def _prepare(app: AppContext, *, topic_name: str = 'R3 元数据话题', turn_id: str = TURN):
    topic_id = app.topics.nodes.create_topic(topic_name).id
    fragment = app.fragments.get_or_create_open(topic_id)
    app.bindings.record_binding(turn_id, topic_id, fragment_id=fragment.id)
    user_message_id, _ = app.memory.append_message(
        topic_id=topic_id,
        role='user',
        content='原问题',
        content_type='text',
        model='fake-user',
        turn_id=turn_id,
    )
    return topic_id, fragment.id, user_message_id


def _ctx(turn_id: str = TURN, user_message_id: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        turn_id=turn_id,
        user_message_id=user_message_id,
        bound_topic=None,
        bound_fragment_id=None,
        mode='normal',
        trace=_Trace(),
    )


def _segments(*texts: str, answer_id: str = PRIMARY, topic_id: str, epoch: int = 1, status: str = 'complete'):
    return [
        {
            'segment_id': f'dl_{short_turn_id(TURN)}_{i + 1}',
            'delta_id': f'dl_{short_turn_id(TURN)}_{i + 1}',
            'answer_id': answer_id,
            'sequence': i + 1,
            'topic_id': topic_id,
            'content': text,
            'status': status,
            'delivery_epoch': epoch,
            'created_at': '2026-12-27T00:00:00+00:00',
            'tool_call_ids': [f'call_{i + 1}_中文'],
            'extra_model_context': {'forbidden': 'never persisted'},
            'tool_results': ['forbidden result'],
        }
        for i, text in enumerate(texts)
    ]


def _answer(*texts: str, answer_id: str = PRIMARY, topic_id: str, epoch: int = 1, status: str = 'complete'):
    segments = _segments(*texts, answer_id=answer_id, topic_id=topic_id, epoch=epoch, status=status)
    return {
        'answer_id': answer_id,
        'topic_id': topic_id,
        'delivery_epoch': epoch,
        'status': status,
        'content': join_answer_segments(texts),
        'segments': segments,
    }


def _assistant_rows(app: AppContext, turn_id: str = TURN) -> list[dict]:
    return [
        dict(row)
        for row in app.conn.execute(
            "SELECT id, content, answer_key, fragment_id, turn_id, raw FROM messages "
            "WHERE role = 'assistant' AND turn_id = ? ORDER BY created_at, id",
            (turn_id,),
        )
    ]


def _result(answer: dict, *, delivery_status: str, final_annotation: str | None = None, verification=None):
    return SimpleNamespace(
        final_content=answer['content'],
        final_answer_id=answer['segments'][-1]['segment_id'],
        final_delivery_status=delivery_status,
        formal_answer=True,
        paused_for_questions=False,
        delivery_body_suppressed=False,
        verification=verification,
        final_annotation=final_annotation,
        answers=[answer],
        segments=list(answer['segments']),
    )


def _count_assistant(app: AppContext) -> int:
    return int(
        app.conn.execute("SELECT COUNT(*) FROM messages WHERE role = 'assistant'").fetchone()[0]
    )


async def test_three_segment_saved_metadata_exact_ranges_and_no_body_copy(app):
    topic_id, fragment_id, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    first = '第一段 **Markdown** 标题\n\n\n- 列表：小明🙂\n\n结尾尾换行\n\n'
    second = '## 第二段\n\n中文与 emoji 👩‍👩‍👧‍👦 同一 Python 字符逐个计。\n```python\nprint("你好")\n```'
    third = '第三段说明 ✅\n\n\n换行后仍不拆。'
    answer = _answer(first, second, third, topic_id=topic_id, status='complete')
    final = answer['content']
    assert '\n\n' in final and first in final
    assert await store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=[answer], status='complete', force=True
    )
    saved = topic_recovery.save_normal_answer(
        app,
        topic_id=topic_id,
        turn_id=TURN,
        user_message_id=user_message_id,
        content=final,
        content_type='text',
        model='fake-p3c-b',
        raw={'verified': {'ok': True}, 'annotation': '系统核对注释'},
        answers=[answer],
        delivery_status='complete',
    )
    assert saved['created'] is True
    rows = _assistant_rows(app)
    assert len(rows) == 1
    row = rows[0]
    assert row['content'] == final
    raw = json.loads(row['raw'])
    # Existing verification facts preserved alongside metadata.
    assert raw['verified'] == {'ok': True} and raw['annotation'] == '系统核对注释'
    meta = raw['answer_segments']
    assert meta['delivery_status'] == 'complete'
    assert meta['answer_id'] == PRIMARY and meta['topic_id'] == topic_id
    assert meta['delivery_epoch'] == 1
    segs_meta = meta['segments']
    assert [s['sequence'] for s in segs_meta] == [1, 2, 3]
    assert [s['segment_id'] for s in segs_meta] == [
        f'dl_{short_turn_id(TURN)}_{i}' for i in (1, 2, 3)
    ]
    # No body duplicate, no tool args/results or extra model context in metadata.
    for seg in segs_meta:
        assert 'content' not in seg
        assert 'tool_results' not in seg and 'extra_model_context' not in seg
        assert seg['topic_id'] == topic_id and seg['answer_id'] == PRIMARY
        assert seg['tool_call_ids'] == [f"call_{seg['sequence']}_中文"]
    # Exact Python str half-open ranges reconstruct each segment verbatim.
    pieces = [final[s['start_offset']:s['end_offset']] for s in segs_meta]
    assert pieces == [first, second, third]
    assert segs_meta[0]['start_offset'] == 0
    assert segs_meta[2]['end_offset'] == len(final)
    # Trailing newlines of the previous segment are kept verbatim; separator
    # characters between ranges are only the minimal ones added by join_answer_segments.
    assert final[segs_meta[0]['end_offset']:segs_meta[1]['start_offset']] == ''
    assert final[segs_meta[1]['end_offset']:segs_meta[2]['start_offset']] == '\n\n'
    assert first.endswith('\n\n') and segs_meta[0]['end_offset'] == len(first)
    assert final == first + second + '\n\n' + third
    # The joined body appears once in the saved message content, never in raw metadata.
    assert row['content'] == final
    assert final not in row['raw']
    assert '第一段 **Markdown** 标题' not in row['raw']
    assert '第三段说明' not in row['raw']
    # Answered staging row: text cleared, metadata-only segments_json + id.
    stage_row = dict(app.conn.execute('SELECT * FROM answer_segments').fetchone())
    assert stage_row['answer_key'] == saved['answer_key']
    assert stage_row['status'] == 'answered'
    assert stage_row['content'] == ''
    assert stage_row['completed_message_id'] == row['id'] and stage_row['completed_at']
    staged_meta = json.loads(stage_row['segments_json'])
    assert [s['segment_id'] for s in staged_meta] == [s['segment_id'] for s in segs_meta]
    for seg in staged_meta:
        assert 'content' not in seg and 'tool_results' not in seg
        assert 'start_offset' in seg and 'end_offset' in seg
    assert '第一段 **Markdown** 标题' not in stage_row['segments_json']
    assert '第三段说明' not in stage_row['segments_json']
    # Read back: same identities/body/ranges via saved metadata.
    reread = read_answer_segments(app.conn, message_id=row['id'])
    assert len(reread) == 3
    assert [s['content'] for s in reread] == [first, second, third]
    assert join_answer_segments(s['content'] for s in reread) == final
    for src, got in zip(segs_meta, reread):
        assert got['segment_id'] == src['segment_id'] and got['delta_id'] == src['delta_id']
        assert got['sequence'] == src['sequence'] and got['status'] == src['status']
        assert got['answer_id'] == PRIMARY and got['topic_id'] == topic_id
        assert got['delivery_epoch'] == 1
        assert got['tool_call_ids'] == src['tool_call_ids']
        assert got['legacy'] is False
        assert got['start_offset'] == src['start_offset'] and got['end_offset'] == src['end_offset']
        assert got['message_id'] == row['id']
    # Also readable by the primary identity key (turn + original user message).
    assert read_answer_segments(app.conn, turn_id=TURN, user_message_id=user_message_id) == reread
    # Idempotent retry: same row, same content, same metadata, no duplicate.
    writes_before = _count_assistant(app)
    again = topic_recovery.save_normal_answer(
        app, topic_id=topic_id, turn_id=TURN, user_message_id=user_message_id,
        content='不应覆盖正文', delivery_status='failed', answers=[answer], model='fake-p3c-b',
    )
    assert again['created'] is False and again['existing'] is True
    assert again['answer_id'] == saved['answer_id']
    assert _count_assistant(app) == writes_before == 1
    same = _assistant_rows(app)[0]
    assert same['content'] == final and same['raw'] == row['raw']
    assert read_answer_segments(app.conn, message_id=row['id']) == reread
    stage_after = dict(app.conn.execute('SELECT * FROM answer_segments').fetchone())
    assert stage_after['segments_json'] == stage_row['segments_json']
    assert stage_after['content'] == '' and stage_after['status'] == 'answered'
    # Next-round short-term context reads one merged assistant answer, no duplicate.
    items = app._short_term_items(topic_id, fragment_id=fragment_id)
    transcript = '\n'.join(str(getattr(it, 'text', '') or '') for it in items)
    assert transcript.count(final) == 1
    assert transcript.count('[assistant] ' + final) == 1
    for piece in (first, second, third):
        assert transcript.count(piece) == 1


@pytest.mark.parametrize(
    ('delivery_status', 'segment_status', 'expected_segment_status', 'expected_delivery'),
    [
        ('complete', 'complete', 'complete', 'complete'),
        ('stopped', 'stopped', 'stopped', 'stopped'),
        ('failed', 'failed', 'failed', 'failed'),
        ('interrupted', 'interrupted', 'interrupted', 'interrupted'),
        ('paused', 'sealed', 'sealed', 'paused'),
    ],
)
async def test_persist_preserves_real_delivery_statuses_and_single_save(
    app, delivery_status, segment_status, expected_segment_status, expected_delivery
):
    topic_id, fragment_id, user_message_id = _prepare(app, topic_name=f'状态-{delivery_status}')
    ctx = _ctx(TURN, user_message_id)
    ctx.bound_topic = topic_id
    ctx.bound_fragment_id = fragment_id
    ctx.current_topic = topic_id
    answer = _answer('甲段中文🙂\n\n', '乙段 Markdown\n\n\n结尾', topic_id=topic_id, status=segment_status)
    # Real loop stages the delivered segments before the final formal save.
    ctx.answer_store = AnswerSegmentStore(app, ctx)
    assert await ctx.answer_store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=[answer], status=segment_status, force=True
    )
    result = _result(answer, delivery_status=delivery_status, final_annotation='批注', verification={'ok': True})
    orch = TurnOrchestrator(app)
    await orch.persist(ctx, SimpleNamespace(model='fake-p3c-b'), _Plan(topic=topic_id), result)
    rows = _assistant_rows(app)
    assert len(rows) == 1
    raw = json.loads(rows[0]['raw'])
    assert raw['verified'] == {'ok': True} and raw['annotation'] == '批注'
    meta = raw['answer_segments']
    assert meta['delivery_status'] == expected_delivery
    assert [s['status'] for s in meta['segments']] == [expected_segment_status, expected_segment_status]
    assert [s['delivery_status'] for s in meta['segments']] == [expected_delivery, expected_delivery]
    assert meta['delivery_status'] != 'answered'
    # Stage answers keeps snapshot status 'answered' separate from business status.
    snap = dict(app.conn.execute('SELECT * FROM answer_segments').fetchone())
    assert snap['status'] == 'answered' and snap['content'] == ''
    assert '甲段中文' not in snap['segments_json']
    read = read_answer_segments(app.conn, message_id=rows[0]['id'])
    assert [s['content'] for s in read] == ['甲段中文🙂\n\n', '乙段 Markdown\n\n\n结尾']
    assert [s['status'] for s in read] == [expected_segment_status, expected_segment_status]
    assert all(s['delivery_status'] == expected_delivery for s in read)
    assert all(s['legacy'] is False for s in read)
    if expected_delivery != 'complete':
        assert 'complete' not in [s['status'] for s in read]
        assert 'complete' != expected_delivery
    # Idempotent persist / re-read: one formal row, same raw metadata + body.
    raw_before = rows[0]['raw']
    await orch.persist(ctx, SimpleNamespace(model='fake-p3c-b'), _Plan(topic=topic_id), result)
    assert len(_assistant_rows(app)) == 1
    assert _assistant_rows(app)[0]['raw'] == raw_before
    assert _assistant_rows(app)[0]['content'] == answer['content']
    assert read_answer_segments(app.conn, message_id=rows[0]['id']) == read
    # Memory transcript: one user + one assistant row only (no duplicate injection).
    roles = [r[0] for r in app.conn.execute('SELECT role FROM messages ORDER BY created_at, id')]
    assert roles == ['user', 'assistant']
    assert len(app._short_term_items(topic_id, fragment_id=fragment_id)) >= 1


def test_stage_paused_preserves_paused_business_status_in_snapshot(app):
    import asyncio

    topic_id, _fragment, user_message_id = _prepare(app)
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    answer = _answer('先给结论。', topic_id=topic_id, status='sealed')
    ok = asyncio.run(
        store.stage(turn_id=TURN, user_message_id=user_message_id, answers=[answer], status='paused', force=True)
    )
    assert ok is True
    snap = dict(app.conn.execute('SELECT * FROM answer_segments').fetchone())
    staged_seg = json.loads(snap['segments_json'])[0]
    # Lifecycle remains the loop's `sealed`; paused is carried as delivery fact.
    assert staged_seg['status'] == 'sealed'
    assert staged_seg['delivery_status'] == 'paused'


def test_legacy_message_without_metadata_stays_single_legacy_segment(app):
    topic_id, fragment_id, _user_message_id = _prepare(app, topic_name='旧消息话题')
    msg_id, _ = app.memory.append_message(
        topic_id=topic_id, role='assistant', content='旧回答第一行\n\n旧回答最后一行',
        content_type='text', model='legacy', raw={'verified': {'ok': True}},
        fragment_id=fragment_id, turn_id=TURN,
    )
    segs = read_answer_segments(app.conn, message_id=msg_id)
    assert len(segs) == 1
    assert segs[0]['legacy'] is True and segs[0]['sequence'] == 1
    assert segs[0]['segment_id'] is None and segs[0]['delta_id'] is None
    assert segs[0]['content'] == '旧回答第一行\n\n旧回答最后一行'
    assert segs[0]['status'] == 'complete'


async def _make_stage_only_partial(app: AppContext, *, status: str, texts: tuple[str, ...]):
    topic_id, fragment_id, user_message_id = _prepare(app, topic_name=f'恢复-{status}')
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    staged_status = 'sealed' if status == 'sealed' else status
    answer = _answer(*texts, topic_id=topic_id, status=staged_status)
    assert await store.stage(
        turn_id=TURN, user_message_id=user_message_id, answers=[answer], status=staged_status, force=True
    ) is True
    # No formal message was saved before the crash, no topic_recovery record.
    assert _assistant_rows(app) == []
    key = topic_recovery.answer_key_for(TURN, user_message_id=user_message_id)
    assert app.conn.execute('SELECT 1 FROM topic_recovery_records').fetchone() is None
    assert app.conn.execute('SELECT 1 FROM topic_answer_runs').fetchone() is None
    return topic_id, fragment_id, user_message_id, key, answer


@pytest.mark.parametrize(
    ('staged_status', 'expected_delivery', 'expected_seg_status'),
    [
        ('streaming', 'interrupted', 'interrupted'),
        ('complete', 'interrupted', 'interrupted'),
        ('stopped', 'stopped', 'stopped'),
        ('failed', 'failed', 'failed'),
        ('paused', 'paused', 'sealed'),
    ],
)
async def test_explicit_restore_of_staged_partial_is_non_complete_model_free_once(
    app, staged_status, expected_delivery, expected_seg_status
):
    import asyncio

    topic_id, fragment_id, user_message_id, key, answer = await _make_stage_only_partial(
        app, status=staged_status, texts=('已交付第一段🙂\n\n', '已交付第二段')
    )
    # The restore entry must never build an adapter / call a model or tools.
    async def _forbidden_build():
        raise AssertionError('recovery must not call the model')

    app.build_adapter = _forbidden_build  # type: ignore[method-assign]
    listed = topic_recovery.list_answer_segment_inbox_records(app.conn, app)
    assert len(listed) == 1
    item = listed[0]
    rec_id = topic_recovery.answer_segment_record_id(key)
    assert item['record_id'] == rec_id and item['state_class'] == 'answer_pending'
    assert item['actions'][0]['id'] == 'retry_answer' and item['actions'][0]['enabled'] is True
    assert item['source'] == 'answer_segments' and item['retryable'] is True
    assert topic_recovery.answer_segment_inbox_record(app.conn, rec_id, app)['record_id'] == rec_id

    # Actual explicit recovery entry through the existing recovery API route/list.
    api = FastAPI()
    api.include_router(build_router(app))
    transport = httpx.ASGITransport(app=api)
    async with httpx.AsyncClient(transport=transport, base_url='http://qio.test') as client:
        inbox_response = await client.get('/api/recovery/records')
        assert inbox_response.status_code == 200, inbox_response.text[:500]
        inbox = inbox_response.json()
        assert [r['record_id'] for r in inbox['records']] == [rec_id]
        detail_response = await client.get(f'/api/recovery/records/{rec_id}')
        assert detail_response.status_code == 200
        assert detail_response.json()['record_id'] == rec_id

    # (the route is exercised again below over the same app state)
    async with httpx.AsyncClient(transport=transport, base_url='http://qio.test') as client:
        response = await client.post(f'/api/recovery/records/{rec_id}/retry-answer', json={})
    assert response.status_code == 200, response.text[:500]
    result = response.json()
    assert result['ok'] is True and result['answered'] is True
    assert result['delivery_status'] == expected_delivery
    assert result['answer'] == answer['content']
    message_id = result['answer_id']
    rows = _assistant_rows(app)
    assert len(rows) == 1 and rows[0]['id'] == message_id
    assert rows[0]['answer_key'] == key
    assert rows[0]['content'] == '已交付第一段🙂\n\n已交付第二段'
    assert rows[0]['fragment_id'] == fragment_id
    assert rows[0]['turn_id'] == TURN
    raw = json.loads(rows[0]['raw'])
    meta = raw['answer_segments']
    assert meta['delivery_status'] == expected_delivery
    assert [s['status'] for s in meta['segments']] == [expected_seg_status, expected_seg_status]
    assert all('content' not in s for s in meta['segments'])
    assert [s['start_offset'] for s in meta['segments']] == [0, len('已交付第一段🙂\n\n')]
    assert [s['end_offset'] for s in meta['segments']] == [len('已交付第一段🙂\n\n'), len(answer['content'])]
    snap = dict(app.conn.execute('SELECT * FROM answer_segments').fetchone())
    assert snap['status'] == 'answered' and snap['content'] == ''
    assert snap['completed_message_id'] == message_id
    assert '已交付第一段' not in snap['segments_json']
    run = dict(app.conn.execute('SELECT * FROM topic_answer_runs').fetchone())
    assert run['status'] == 'answered' and run['answer_id'] == message_id
    read = read_answer_segments(app.conn, message_id=message_id)
    assert [s['content'] for s in read] == ['已交付第一段🙂\n\n', '已交付第二段']
    assert [s['status'] for s in read] == [expected_seg_status, expected_seg_status]
    assert [s['segment_id'] for s in read] == [s['segment_id'] for s in answer['segments']]
    assert [s['tool_call_ids'] for s in read] == [s['tool_call_ids'] for s in answer['segments']]
    assert all(s['delivery_status'] == expected_delivery for s in read)
    if expected_delivery != 'complete':
        assert 'complete' not in [s['status'] for s in read]
    # After restore the synthetic pending item disappears from the inbox.
    assert topic_recovery.list_answer_segment_inbox_records(app.conn, app) == []
    detail = topic_recovery.answer_segment_inbox_record(app.conn, rec_id, app)
    assert detail['answered'] is True and detail['answer_id'] == message_id
    # Idempotent: direct production service retry returns the same answer once.
    again = await topic_recovery.retry_topic_answer(app, rec_id, expected_class='topic_answer_recovery')
    assert again['ok'] is True and again['answer_id'] == message_id
    assert len(_assistant_rows(app)) == 1
    assert read_answer_segments(app.conn, message_id=message_id) == read
    # One logical answer = one assistant body in history; memory rows unchanged.
    roles = [r[0] for r in app.conn.execute('SELECT role FROM messages ORDER BY created_at, id')]
    assert roles == ['user', 'assistant']


async def test_answer_seg_recovery_not_offered_for_live_turn_and_stage_active_excluded(app):
    import asyncio

    topic_id, fragment_id, user_message_id, key, answer = await _make_stage_only_partial(
        app, status='streaming', texts=('正在交付但本轮仍活跃',)
    )
    # Simulate the still-running owner by putting a matching entry in the live snapshot.
    class _Live:
        def snapshot(self):
            return {'running': {'turn_id': TURN}, 'queued': []}

    live_ctx = SimpleNamespace(conn=app.conn, app=app, turns=_Live())
    assert topic_recovery.list_answer_segment_inbox_records(app.conn, live_ctx) == []
    blocked = await topic_recovery.restore_answer_segment(
        live_ctx, topic_recovery.answer_segment_record_id(key)
    )
    assert blocked.get('status_code') == 202 and blocked.get('in_progress') is True
    assert _assistant_rows(app) == []
    # After the turn is no longer live the same explicit entry restores it.
    ok = await topic_recovery.restore_answer_segment(
        app, topic_recovery.answer_segment_record_id(key)
    )
    assert ok['ok'] is True and ok['delivery_status'] == 'interrupted'
    assert len(_assistant_rows(app)) == 1


def test_restore_with_existing_formal_answer_never_rewrites_or_duplicates(app):
    import asyncio

    topic_id, fragment_id, user_message_id = _prepare(app, topic_name='已保存不重写')
    ctx = _ctx(TURN, user_message_id)
    store = AnswerSegmentStore(app, ctx)
    answer = _answer('最终正式正文第一段', '第二段', topic_id=topic_id, status='complete')
    assert asyncio.run(
        store.stage(turn_id=TURN, user_message_id=user_message_id, answers=[answer], status='complete', force=True)
    ) is True
    saved = topic_recovery.save_normal_answer(
        app, topic_id=topic_id, turn_id=TURN, user_message_id=user_message_id,
        content=answer['content'], answers=[answer], delivery_status='complete', model='fake-p3c-b',
    )
    raw_before = _assistant_rows(app)[0]['raw']
    key = saved['answer_key']
    outcome = asyncio.run(topic_recovery.restore_answer_segment(
        app, topic_recovery.answer_segment_record_id(key)
    ))
    assert outcome['ok'] is True and outcome['existing'] is True
    assert outcome['answer_id'] == saved['answer_id']
    rows = _assistant_rows(app)
    assert len(rows) == 1 and rows[0]['raw'] == raw_before
    assert rows[0]['content'] == answer['content']
    assert topic_recovery.list_answer_segment_inbox_records(app.conn, app) == []
