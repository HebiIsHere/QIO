"""Schema definitions and ordered migrations.

Schema version 1 covers the 9 tables agreed in design review:
nodes / edges / fragments / messages / memory_index / knowledge /
cursor / credentials / credential_audit.
"""

MIGRATIONS: list[tuple[int, list[str]]] = [
    (
        1,
        [
            """
            CREATE TABLE IF NOT EXISTS nodes (
                id         TEXT PRIMARY KEY,
                type       TEXT NOT NULL CHECK (type IN ('user','entity','topic')),
                name       TEXT NOT NULL,
                meta       TEXT NOT NULL DEFAULT '{}',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_nodes_type ON nodes(type)",
            """
            CREATE TABLE IF NOT EXISTS edges (
                id         TEXT PRIMARY KEY,
                src        TEXT NOT NULL REFERENCES nodes(id),
                dst        TEXT NOT NULL REFERENCES nodes(id),
                type       TEXT NOT NULL CHECK (type IN ('mention','related','owns')),
                weight     REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (src, dst, type)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src)",
            "CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst)",
            """
            CREATE TABLE IF NOT EXISTS fragments (
                id               TEXT PRIMARY KEY,
                topic_id         TEXT NOT NULL REFERENCES nodes(id),
                start_message_id TEXT,
                end_message_id   TEXT,
                summary          TEXT,
                summary_model    TEXT,
                summary_version  INTEGER NOT NULL DEFAULT 0,
                created_at       TEXT NOT NULL,
                closed_at        TEXT,
                meta             TEXT NOT NULL DEFAULT '{}'
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_fragments_topic ON fragments(topic_id)",
            """
            CREATE TABLE IF NOT EXISTS messages (
                id           TEXT PRIMARY KEY,
                fragment_id  TEXT REFERENCES fragments(id),
                role         TEXT NOT NULL CHECK (role IN ('user','assistant','tool','system')),
                content      TEXT NOT NULL DEFAULT '',
                content_type TEXT NOT NULL DEFAULT 'text',
                model        TEXT,
                raw          TEXT NOT NULL DEFAULT '{}',
                created_at   TEXT NOT NULL,
                storage_tier TEXT NOT NULL DEFAULT 'hot' CHECK (storage_tier IN ('hot','cold'))
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_messages_fragment ON messages(fragment_id)",
            "CREATE INDEX IF NOT EXISTS idx_messages_created ON messages(created_at)",
            """
            CREATE TABLE IF NOT EXISTS memory_index (
                id             TEXT PRIMARY KEY,
                fragment_id    TEXT NOT NULL REFERENCES fragments(id),
                topic_id       TEXT NOT NULL REFERENCES nodes(id),
                entity_ids     TEXT NOT NULL DEFAULT '[]',
                keywords       TEXT NOT NULL DEFAULT '[]',
                title          TEXT,
                token_estimate INTEGER NOT NULL DEFAULT 0,
                created_at     TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_memory_index_topic ON memory_index(topic_id)",
            """
            CREATE TABLE IF NOT EXISTS knowledge (
                id            TEXT PRIMARY KEY,
                category      TEXT NOT NULL CHECK (category IN
                              ('user_profile','agent_self','goal','general_fact','tool_experience')),
                state         TEXT NOT NULL CHECK (state IN
                              ('draft','pending_review','verified','active','expired','revoked')),
                content       TEXT NOT NULL,
                supersedes_id TEXT REFERENCES knowledge(id),
                topic_id      TEXT REFERENCES nodes(id),
                entity_ids    TEXT NOT NULL DEFAULT '[]',
                provenance    TEXT NOT NULL DEFAULT '{}',
                confidence    REAL,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                activated_at  TEXT,
                expired_at    TEXT,
                export        INTEGER NOT NULL DEFAULT 0
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_knowledge_state ON knowledge(state)",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_topic ON knowledge(topic_id)",
            """
            CREATE TABLE IF NOT EXISTS cursor (
                id          TEXT PRIMARY KEY,
                topic_id    TEXT REFERENCES nodes(id),
                fragment_id TEXT REFERENCES fragments(id),
                anchor_type TEXT NOT NULL CHECK (anchor_type IN ('active','pending','history')),
                updated_at  TEXT NOT NULL
            )
            """,
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_cursor_active ON cursor(anchor_type) WHERE anchor_type IN ('active','pending')",
            """
            CREATE TABLE IF NOT EXISTS credentials (
                id            TEXT PRIMARY KEY,
                version       INTEGER NOT NULL DEFAULT 1,
                tags          TEXT NOT NULL DEFAULT '[]',
                endpoint      TEXT,
                default_model TEXT,
                scope         TEXT NOT NULL DEFAULT 'null',
                budget        REAL,
                budget_used   REAL NOT NULL DEFAULT 0,
                status        TEXT NOT NULL DEFAULT 'active'
                              CHECK (status IN ('active','revoked','expired')),
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                last_used_at  TEXT,
                note          TEXT
            )
            """,
            """
            CREATE TABLE IF NOT EXISTS credential_audit (
                id            TEXT PRIMARY KEY,
                credential_id TEXT NOT NULL REFERENCES credentials(id),
                action        TEXT NOT NULL CHECK (action IN ('create','update','revoke','test')),
                from_version  INTEGER,
                to_version    INTEGER,
                triggered_by  TEXT,
                created_at    TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_credential_audit_cred ON credential_audit(credential_id)",
        ],
    ),
    (
        2,
        [
            """
            CREATE TABLE IF NOT EXISTS entity_mentions (
                id            TEXT PRIMARY KEY,
                entity_name   TEXT NOT NULL,
                topic_id      TEXT REFERENCES nodes(id),
                mention_count INTEGER NOT NULL DEFAULT 0,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                UNIQUE (entity_name, topic_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_entity_mentions_name ON entity_mentions(entity_name)",
        ],
    ),
    (
        3,
        [
            # knowledge entries attach to any graph node (topic/entity/user)
            "ALTER TABLE knowledge ADD COLUMN node_ids TEXT NOT NULL DEFAULT '[]'",
            # migrate existing topic_id values into node_ids (json_array -> valid JSON)
            "UPDATE knowledge SET node_ids = json_array(topic_id) WHERE topic_id IS NOT NULL AND node_ids = '[]'",

            "CREATE INDEX IF NOT EXISTS idx_knowledge_node ON knowledge(node_ids)",
        ],
    ),
    (
        4,
        [
            """
            CREATE TABLE IF NOT EXISTS embeddings (
                id         TEXT PRIMARY KEY,
                doc_type   TEXT NOT NULL CHECK (doc_type IN ('memory_index','topic')),
                ref_id     TEXT NOT NULL,
                model      TEXT NOT NULL,
                dims       INTEGER NOT NULL,
                vector     BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (doc_type, ref_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_embeddings_ref ON embeddings(doc_type, ref_id)",
            """
            CREATE TABLE IF NOT EXISTS settings (
                key        TEXT PRIMARY KEY,
                value      TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
        ],
    ),
    (
        5,
        [
            """
            CREATE TABLE IF NOT EXISTS tools (
                id         TEXT PRIMARY KEY,
                name       TEXT NOT NULL UNIQUE,
                definition TEXT NOT NULL,
                status     TEXT NOT NULL DEFAULT 'active'
                           CHECK (status IN ('active','removed')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_tools_status ON tools(status)",
        ],
    ),

    (
        6,
        [
            """
            CREATE TABLE IF NOT EXISTS tool_calls (
                id         TEXT PRIMARY KEY,
                topic_id   TEXT,
                tool_name  TEXT NOT NULL,
                arguments  TEXT NOT NULL DEFAULT '{}',
                result     TEXT NOT NULL DEFAULT '',
                ok         INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_tool_calls_topic ON tool_calls(topic_id)",
            "CREATE INDEX IF NOT EXISTS idx_tool_calls_created ON tool_calls(created_at)",
        ],
    ),
    (
        7,
        [
            """
            CREATE TABLE IF NOT EXISTS entity_cards (
                id         TEXT PRIMARY KEY,
                node_id    TEXT REFERENCES nodes(id),
                name       TEXT NOT NULL,
                aliases    TEXT NOT NULL DEFAULT '[]',
                kind       TEXT,
                summary    TEXT,
                attributes TEXT NOT NULL DEFAULT '[]',
                state      TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_entity_cards_node ON entity_cards(node_id)",
            # 重建 edges：放开 type 的 CHECK，支持任意关系类型（母子/属于/饲养…）
            """
            CREATE TABLE IF NOT EXISTS edges_v2 (
                id         TEXT PRIMARY KEY,
                src        TEXT NOT NULL REFERENCES nodes(id),
                dst        TEXT NOT NULL REFERENCES nodes(id),
                type       TEXT NOT NULL,
                weight     REAL NOT NULL DEFAULT 1.0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (src, dst, type)
            )
            """,
            "INSERT INTO edges_v2 (id, src, dst, type, weight, created_at, updated_at) "
            "SELECT id, src, dst, type, weight, created_at, updated_at FROM edges",
            "DROP TABLE edges",
            "ALTER TABLE edges_v2 RENAME TO edges",
            "CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src)",
            "CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst)",
            # 重建 embeddings：doc_type 支持 entity_card
            """
            CREATE TABLE IF NOT EXISTS embeddings_v2 (
                id         TEXT PRIMARY KEY,
                doc_type   TEXT NOT NULL CHECK (doc_type IN ('memory_index','topic','entity_card')),
                ref_id     TEXT NOT NULL,
                model      TEXT NOT NULL,
                dims       INTEGER NOT NULL,
                vector     BLOB NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE (doc_type, ref_id)
            )
            """,
            "INSERT INTO embeddings_v2 (id, doc_type, ref_id, model, dims, vector, created_at, updated_at) "
            "SELECT id, doc_type, ref_id, model, dims, vector, created_at, updated_at FROM embeddings",
            "DROP TABLE embeddings",
            "ALTER TABLE embeddings_v2 RENAME TO embeddings",
        ],
    ),
    (
        8,
        [
            # Soft enable/disable without conflating with `revoked`/`expired`.
            # Policy and secret reads treat `enabled = 0` as unusable.
            "ALTER TABLE credentials ADD COLUMN enabled INTEGER NOT NULL DEFAULT 1",
        ],
    ),
    (
        9,
        [
            # Authorization is now expressed by tags (+ resolve required_tags),
            # the enabled flag, and a tool's credential_ref binding. The per-key
            # requestor whitelist (`scope`) is removed.
            "ALTER TABLE credentials DROP COLUMN scope",
        ],
    ),
    (
        10,
        [
            # Agent Trace：单轮 turn 的可观测性文档（JSON 列，避免保存大段原文）。
            """
            CREATE TABLE IF NOT EXISTS turn_traces (
                turn_id       TEXT PRIMARY KEY,
                status        TEXT NOT NULL DEFAULT 'running',
                started_at    TEXT NOT NULL,
                ended_at      TEXT,
                duration_ms   INTEGER,
                initial_topic TEXT,
                final_topic   TEXT,
                topic         TEXT NOT NULL DEFAULT '{}',
                injection     TEXT NOT NULL DEFAULT '{}',
                model_calls   TEXT NOT NULL DEFAULT '[]',
                tool_runs     TEXT NOT NULL DEFAULT '[]',
                writes        TEXT NOT NULL DEFAULT '{}',
                warnings      TEXT NOT NULL DEFAULT '[]',
                error         TEXT,
                final_preview TEXT NOT NULL DEFAULT ''
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_turn_traces_started ON turn_traces(started_at DESC)",
            "CREATE INDEX IF NOT EXISTS idx_turn_traces_status ON turn_traces(status)",
        ],
    ),
    (
        11,
        [
            # 从历史继续（第二阶段）：新片段记住它接续的是哪一段历史。
            # 旧片段保持不变（关闭的 Fragment 不得重新修改），分支关系只写在新行上。
            "ALTER TABLE fragments ADD COLUMN source_fragment_id TEXT",
        ],
    ),
    (
        12,
        [
            # 产品规则：「同一个 Topic 同时只能有一个开放 Fragment」。
            # 只靠 Python 的「先 SELECT 再 INSERT」在并发或中途失败时会破掉它，
            # 所以把规则交给数据库（部分唯一索引）。
            #
            # 但已有用户的库里可能已经存在多个开放片段 —— 直接建索引会让应用启动失败。
            # 因此先做**不删数据**的归一化：同一 topic 下只保留 (created_at, id) 最大的一条
            # 为开放，其余的存在时间较早的开放片段按自己的 created_at 归档关闭。
            """
            UPDATE fragments
               SET closed_at = created_at
             WHERE closed_at IS NULL
               AND EXISTS (
                     SELECT 1 FROM fragments AS newer
                      WHERE newer.topic_id = fragments.topic_id
                        AND newer.closed_at IS NULL
                        AND (newer.created_at > fragments.created_at
                             OR (newer.created_at = fragments.created_at
                                 AND newer.id > fragments.id))
                   )
            """,
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_fragments_one_open_per_topic "
            "ON fragments(topic_id) WHERE closed_at IS NULL",
        ],
    ),
    (
        13,
        [
            # 阶段 1：把「这一轮属于哪个 Topic / 哪个 Fragment」从「写入时再看一眼 Anchor」
            # 变成**一条持久绑定**。绑定在轮前确定，写入、导航推进、失败收尾都读同一条，
            # 因此后面的导航变化不会把已经提交的消息搬走。
            #
            # write_state: open | closed —— 写入是否还在进行（用于「尚有未完成写入的片段不得封存」）。
            # status: 该轮的终态（completed/failed/cancelled/unavailable），运行中为 NULL。
            """
            CREATE TABLE IF NOT EXISTS turn_bindings (
                turn_id       TEXT PRIMARY KEY,
                topic_id      TEXT NOT NULL,
                fragment_id   TEXT,
                intent_id     TEXT,
                intent_version INTEGER,
                write_state   TEXT NOT NULL DEFAULT 'open',
                status        TEXT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_turn_bindings_topic ON turn_bindings(topic_id)",
            "CREATE INDEX IF NOT EXISTS idx_turn_bindings_fragment ON turn_bindings(fragment_id)",
            # 用户「从某段历史继续」的接续意图：点击时只登记，真正执行到本轮消息时才落实。
            # 不复用「模型建议换话题、等待确认」的 pending 状态（两者含义不同）。
            """
            CREATE TABLE IF NOT EXISTS continuation_intents (
                intent_id            TEXT PRIMARY KEY,
                topic_id             TEXT NOT NULL,
                source_fragment_id   TEXT,
                version              INTEGER NOT NULL DEFAULT 1,
                state                TEXT NOT NULL DEFAULT 'registered',
                resolved_fragment_id TEXT,
                request_id           TEXT,
                created_at           TEXT NOT NULL,
                updated_at           TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_continuation_intents_state ON continuation_intents(state)",
            # 同一个 request_id 只能有一条意图：传输层重发不会制造第二条接续路径。
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_continuation_intents_request "
            "ON continuation_intents(request_id) WHERE request_id IS NOT NULL",
        ],
    ),
    (
        14,
        [
            # 阶段 1 / 阶段 3 需要的片段元信息：
            # - relation_type：这条片段与它来源的关系（普通延续 / 历史重新展开 / 未知旧数据）
            # - boundary_reason：为什么在这里分段（容量 / 阶段变化 / 历史接续 / 其他）
            # - same_stage：容量延续是否仍在同一阶段（1/0，未知为 NULL）
            # - content_version：封存时固定的内容版本，派生任务（摘要/索引/实体）据此防止迟到结果覆盖新内容
            "ALTER TABLE fragments ADD COLUMN relation_type TEXT",
            "ALTER TABLE fragments ADD COLUMN boundary_reason TEXT",
            "ALTER TABLE fragments ADD COLUMN same_stage INTEGER",
            "ALTER TABLE fragments ADD COLUMN content_version INTEGER NOT NULL DEFAULT 0",
            "CREATE INDEX IF NOT EXISTS idx_fragments_source ON fragments(source_fragment_id)",
        ],
    ),
    (
        15,
        [
            # 阶段 2：派生任务（摘要 / 索引 / 实体 / 知识）。
            #
            # 为什么要单独一张表：封存片段是**对话本身**的状态（必须立刻完成、
            # 事务内完成），而摘要与索引是**可重试的派生数据**。以前两者绑在一起，
            # 结果就是「为了封块要等一次模型调用」，失败还会把封存一起拖回去。
            #
            # UNIQUE(kind, fragment_id, content_version) 保证同一份内容只派发一次：
            # 任务重试、进程重启、迟到结果都不会重复制造知识/实体/索引。
            """
            CREATE TABLE IF NOT EXISTS derived_tasks (
                id              TEXT PRIMARY KEY,
                kind            TEXT NOT NULL,
                fragment_id     TEXT NOT NULL,
                content_version INTEGER NOT NULL,
                state           TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                last_error      TEXT,
                run_after       TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                UNIQUE (kind, fragment_id, content_version)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_derived_tasks_due ON derived_tasks(state, run_after)",
            "CREATE INDEX IF NOT EXISTS idx_derived_tasks_fragment ON derived_tasks(fragment_id)",
        ],
    ),
    (
        16,
        [
            # 阶段 3：旧数据的关系与内容版本。
            #
            # 坏关系（指向不存在的片段、或指向别的话题的片段）不能留着假装是路径：
            # 断开来源并保留 unknown。历史本体（消息与摘要）一行不动。
            # 顺序很重要：**先断开坏来源，再按来源标记关系类型** ——
            # 反过来会把「来源已经不成立」的行也标成历史接续。
            """
            UPDATE fragments
               SET source_fragment_id = NULL
             WHERE source_fragment_id IS NOT NULL
               AND NOT EXISTS (
                     SELECT 1 FROM fragments AS src
                      WHERE src.id = fragments.source_fragment_id
                        AND src.topic_id = fragments.topic_id
                   )
            """,
            # 关系列是新加的，旧行全是 NULL。按「能确认到什么程度」分两档：
            # * 有 source_fragment_id 的（迁移 11 起只有「从历史继续」会写这个字段）
            #   → 可以确认是历史重新展开；
            # * 其余（普通延续，但分不清容量分段还是阶段变化）→ unknown，不猜。
            """
            UPDATE fragments
               SET relation_type = 'history_reopen'
             WHERE relation_type IS NULL AND source_fragment_id IS NOT NULL
            """,
            "UPDATE fragments SET relation_type = 'unknown' WHERE relation_type IS NULL",
            # 内容版本：封存过的旧片段用「消息条数」补齐，派生任务据此校验迟到结果。
            """
            UPDATE fragments
               SET content_version = (
                     SELECT COUNT(*) FROM messages WHERE messages.fragment_id = fragments.id
                   )
             WHERE content_version = 0
               AND closed_at IS NOT NULL
               AND EXISTS (SELECT 1 FROM messages WHERE messages.fragment_id = fragments.id)
            """,
            # 缺少摘要的旧封存片段：登记一次幂等补齐任务（这里不调用模型）。
            """
            INSERT OR IGNORE INTO derived_tasks
                (id, kind, fragment_id, content_version, state, attempts, last_error,
                 run_after, created_at, updated_at)
            SELECT 'task_backfill_' || id, 'summary', id, content_version, 'pending', 0, NULL,
                   NULL, datetime('now'), datetime('now')
              FROM fragments
             WHERE closed_at IS NOT NULL
               AND (summary IS NULL OR summary = '')
               AND content_version > 0
            """,
        ],
    ),
    (
        17,
        [
            # 阶段 4：容量按「真实轮次」统计，而不是按消息条数。
            # 消息带上它所属的轮次之后，「系统通知 / 工具消息不计轮」才可判定；
            # 绑带上记一句「这一轮是不是系统驱动的」，用于把通知轮排除在计数之外。
            "ALTER TABLE messages ADD COLUMN turn_id TEXT",
            "CREATE INDEX IF NOT EXISTS idx_messages_turn ON messages(turn_id)",
            "ALTER TABLE turn_bindings ADD COLUMN system INTEGER NOT NULL DEFAULT 0",
        ],
    ),
    (
        18,
        [
            # 阶段 4：容量分段要**记住它接的是哪一段**。
            #
            # 之前的做法是：容量到点 → 封存 → 下一个消息来了再 lazy 建新片段，
            # 于是新片段没有来源、也没有 same_stage —— 路径在容量边界断掉，
            # 而规格要求「容量延续保留同阶段」。
            #
            # 这里只登记「下一次在这个话题上建片段时，它接谁」这条待用信息；
            # 真正的片段仍然在**确实有消息要写**时才创建（不制造空片段）。
            """
            CREATE TABLE IF NOT EXISTS fragment_continuations (
                topic_id           TEXT PRIMARY KEY,
                source_fragment_id TEXT NOT NULL,
                same_stage         INTEGER NOT NULL DEFAULT 1,
                reason             TEXT,
                created_at         TEXT NOT NULL
            )
            """,
        ],
    ),
    (
        19,
        [
            # 轨迹表以前只落「结果正文」，失败的调用落下来是一片空白 ——
            # 事后无法回答「它当时为什么失败」。失败原因必须有自己的列。
            "ALTER TABLE tool_calls ADD COLUMN error TEXT",
        ],
    ),
    (
        20,
        [
            # 工具调用历史：用户能回看的完整记录（打码后的参数与输出全文）。
            # 与轨迹表分工不同 —— 轨迹是审计摘要且可被用户关掉，这里是复盘用的正文。
            """
            CREATE TABLE IF NOT EXISTS tool_records (
                id             TEXT PRIMARY KEY,
                turn_id        TEXT NOT NULL,
                topic_id       TEXT,
                call_id        TEXT NOT NULL DEFAULT '',
                seq            INTEGER NOT NULL DEFAULT 0,
                tool_name      TEXT NOT NULL,
                arguments      TEXT NOT NULL DEFAULT '{}',
                output         TEXT NOT NULL DEFAULT '',
                status         TEXT NOT NULL DEFAULT 'success',
                error          TEXT NOT NULL DEFAULT '',
                duration_ms    INTEGER,
                truncated      INTEGER NOT NULL DEFAULT 0,
                output_missing INTEGER NOT NULL DEFAULT 0,
                missing_reason TEXT NOT NULL DEFAULT '',
                created_at     TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_tool_records_turn ON tool_records(turn_id)",
            "CREATE INDEX IF NOT EXISTS idx_tool_records_created ON tool_records(created_at)",
            """
            CREATE UNIQUE INDEX IF NOT EXISTS idx_tool_records_call
                ON tool_records(turn_id, call_id) WHERE call_id <> ''
            """,
        ],
    ),
    (
        21,
        [
            # 凭据体验：把「保存成功」与「验证通过」拆成两件事 ——
            # 保存只说明配置安全写入了；验证是一次真实调用，结果单独记。
            # `kind` 存连接协议，避免「测试用 OpenAI 客户端、正式跑 Anthropic 分支」
            # 这种两边不一致（历史行留 NULL，运行期按地址回退判断）。
            "ALTER TABLE credentials ADD COLUMN kind TEXT",
            "ALTER TABLE credentials ADD COLUMN verify_state TEXT NOT NULL DEFAULT 'unverified'",
            "ALTER TABLE credentials ADD COLUMN verified_at TEXT",
            "ALTER TABLE credentials ADD COLUMN verify_error TEXT",
            "ALTER TABLE credentials ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0",
            # 旧数据兼容：本次改动之前建的凭据都是「正在用」的，不能因为新增了一个
            # 验证状态就把它们标成未验证并停用。legacy = 按老行为视为可用。
            "UPDATE credentials SET verify_state = 'legacy'",
            # 旧库里第一条可用的主对话凭据成为显式默认项（新库这条语句不动任何行）。
            """UPDATE credentials SET is_default = 1 WHERE id = (
                   SELECT id FROM credentials
                    WHERE status = 'active' AND enabled = 1
                      AND tags LIKE '%"main-loop"%'
                    ORDER BY created_at, id LIMIT 1)""",
        ],
    ),
    (
        22,
        [
            # 用量归因：以前只有 budget_used 一个数字（而且运行期从不回写），
            # 「已用量」永远是 0，上限也就不可能生效。这里补上「进 / 出」两列，
            # 让界面能分开显示；budget_used 仍然保留为合计，预算闸门只认它。
            "ALTER TABLE credentials ADD COLUMN usage_input REAL NOT NULL DEFAULT 0",
            "ALTER TABLE credentials ADD COLUMN usage_output REAL NOT NULL DEFAULT 0",
        ],
    ),
    (
        23,
        [
            # 审批跨重启：等待中的审批以前只活在进程内存里，重启后它既不会执行，
            # 也没人告诉用户「那件事没做」。这里把每一次请求落一行，重启时把
            # 仍然是 pending 的记录标成 interrupted —— 读出来就是「那一次没有执行」。
            """
            CREATE TABLE IF NOT EXISTS pending_approvals (
                approval_id TEXT PRIMARY KEY,
                kind        TEXT NOT NULL,
                payload     TEXT NOT NULL DEFAULT '{}',
                turn_id     TEXT,
                session_id  TEXT,
                created_at  TEXT NOT NULL,
                expires_at  TEXT,
                status      TEXT NOT NULL DEFAULT 'pending',
                resolved_at TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_pending_approvals_status ON pending_approvals(status)",
        ],
    ),
    (
        24,
        [
            # Trace 阶段时间：一轮的时间去向（见 agent/trace/phases.py）。
            # 以前只记模型/工具耗时，一次真实 turn 的 49.8 秒在 Trace 里无法解释。
            # 旧行默认 '{}'，读取端按「没有阶段账本」处理（向后兼容）。
            "ALTER TABLE turn_traces ADD COLUMN phases TEXT NOT NULL DEFAULT '{}'",
        ],
    ),
    (
        25,
        [
            # Turn 队列台账：排队中的用户消息以前只活在进程内存里，重启即静默消失。
            # 这里给每一个**被 API 接受过**的 turn 落一行，并区分
            # queued / running / 终态 / interrupted（见 storage/turn_journal.py）。
            """
            CREATE TABLE IF NOT EXISTS turn_journal (
                turn_id         TEXT PRIMARY KEY,
                message         TEXT NOT NULL DEFAULT '',
                topic_id        TEXT,
                notify          INTEGER NOT NULL DEFAULT 0,
                status          TEXT NOT NULL DEFAULT 'queued',
                created_at      TEXT NOT NULL,
                started_at      TEXT,
                ended_at        TEXT,
                updated_at      TEXT NOT NULL,
                reason          TEXT,
                user_message_id TEXT,
                recovered_at    TEXT,
                recovered_by    TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_turn_journal_status ON turn_journal(status)",
            "CREATE INDEX IF NOT EXISTS idx_turn_journal_created ON turn_journal(created_at)",
        ],
    ),
    (
        # 号段选择：26 / 27 / 28 已被同基线的其它修复分支占用（附件发送、进程审计、
        # 统一进程流等分支各自用到了 28），基线 main（6e073e9）自己停在 25。
        # `apply_migrations` 是「target <= 已记录版本就跳过」，所以如果这里也用 26，
        # 任何被那些分支碰过的**存量库**都会把这条迁移整段跳过去 —— 结果是
        # `instances` 表不存在、`AppContext.__init__` 直接抛
        # `sqlite3.OperationalError: no such table: instances`，后端起不来。
        # 取 29（= 已知最大号 28 + 1）保证：无论那些分支先合还是后合，
        # 这条迁移对任何存量库都**必然**会被应用一次。
        29,
        [
            # 实例归属（契约 C1）：一个进程实例在库里有身份，其它实例才能判断
            # 「它写下的记录现在还算不算活着」。
            #
            # 为什么需要：以前启动恢复只有一句「把 leave 的 pending/queued/running
            # 全标成 interrupted」—— 隐含假设「数据库只有我一个写入者」。第二个后端
            # 实例（多开、重启期间旧的还没退）一启动，就会把**还在跑**的实例的任务和
            # 待确认事项全部标成中断，并在它的恢复里重复认领同一批派生任务。
            #
            # 判据不许只看 pid 或只看时间阈值（两者都会误判）：
            #   exited_at 非空            → 死（显式退出）
            #   心跳新鲜（<= HEARTBEAT_TTL）→ 活
            #   心跳过期 **且** pid 不存在  → 死
            #   其余                      → 未知（unknown）—— 未知一律不改状态。
            """
            CREATE TABLE IF NOT EXISTS instances (
                instance_id    TEXT PRIMARY KEY,
                pid            INTEGER,
                host           TEXT,
                started_at     TEXT NOT NULL,
                last_heartbeat TEXT NOT NULL,
                exited_at      TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_instances_heartbeat ON instances(last_heartbeat)",
            # 记录 → 实例的归属。**一张表覆盖所有记录类型**（turn / approval / 派生任务），
            # 避免每种记录各自长一列 owner 而彼此口径不一。
            # 主键 (record_type, record_id) 让归属唯一：同一条记录不可能同时属于两个实例。
            """
            CREATE TABLE IF NOT EXISTS record_owners (
                record_type TEXT NOT NULL,
                record_id   TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                PRIMARY KEY (record_type, record_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_record_owners_instance ON record_owners(instance_id)",
            # turn_journal 自己的归属列：队列台账是恢复的第一入口，读它时
            # 不必再 join 一次归属表（老行为：所属者未知）。
            "ALTER TABLE turn_journal ADD COLUMN owner_instance_id TEXT",
            "CREATE INDEX IF NOT EXISTS idx_turn_journal_owner ON turn_journal(owner_instance_id)",
            # 派生任务的归属（契约 C7 需要 kind/owner_instance_id/claim_generation/
            # attempts/last_error）。kind / attempts / last_error 在迁移 15 已有，
            # 这里只补缺的两列：owner_instance_id 与 claim_generation。
            # claim_generation 由认领方递增：迟到结果带着旧 generation 回来时被丢弃。
            "ALTER TABLE derived_tasks ADD COLUMN owner_instance_id TEXT",
            "ALTER TABLE derived_tasks ADD COLUMN claim_generation INTEGER NOT NULL DEFAULT 0",
            # 待确认事项（审批）的归属列：与 record_owners 双写，
            # 让「启动时该不该把它标成 interrupted」能按实例判定，而不是一律标。
            "ALTER TABLE pending_approvals ADD COLUMN owner_instance_id TEXT",
            # 知识版本链（契约 C4，B 组用）：只加身份列，**不在这里回填**。
            # 回填（chain_id=链根 id、version=1+祖先数）由 B 在读写侧用
            # 「列存在则用、不存在则降级」的适配层处理：历史库可能有同链重复
            # active，在本迁移里回填或建唯一索引会让迁移直接失败，与「保守保留
            # 原文与历史」冲突。每链唯一 active 由 B 在写入侧（BEGIN IMMEDIATE +
            # 条件校验）保证。
            "ALTER TABLE knowledge ADD COLUMN chain_id TEXT",
            "ALTER TABLE knowledge ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chain ON knowledge(chain_id, version)",
            # 实体卡片人工纠正保护（M04，C 组用）：
            # revision 用来判断「这条卡片被人工改过几次」；
            # field_meta 承载各字段 source(user/auto)+revision、用户删除属性的墓碑、
            # 以及冲突时保留的可管理候选。旧行默认 0 / '{}'（没有人工修订记录）。
            "ALTER TABLE entity_cards ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE entity_cards ADD COLUMN field_meta TEXT NOT NULL DEFAULT '{}'",
        ],
    ),
    (
        # B01 补偿迁移：**高版本存量库不能漏对象**。
        #
        # 为什么需要它（真实踩到过）：`apply_migrations` 的语义是「target <= 已记录版本
        # 就整条跳过」，而 schema_version 是**只看版本号**、不看对象的。于是只要有一个
        # 存量库把版本号记到了 29（例如被某个兄弟分支的迁移碰过、或迁移 29 的 DDL 只落下
        # 一半就被旧代码/手改弄丢了），迁移 29 就永远不会再跑：`instances` 表不存在，
        # `AppContext.__init__` 直接抛 `sqlite3.exceptions.OperationalError: no such table:
        # instances`，后端起不来；缺列则更隐晦 —— 读到一半才炸。
        #
        # 这一条是**纯补偿**：只按 `IF NOT EXISTS` /「对象已存在就跳过」的幂等写法把本轮
        # 必需对象补齐，**不动任何一行的用户数据**（没有 DROP / DELETE / UPDATE）。
        # 它不改迁移 1–29 的含义；`storage/migrate.py` 的 `verify_required_objects()`
        # 还会在迁移序列跑完之后**按对象**再核一遍，缺了就重放这一条，仍缺就抛
        # `SchemaIncompleteError`（不再静默放过）。
        #
        # 顺序要求：每条 `ALTER TABLE ... ADD COLUMN` 之前必须先 `CREATE TABLE IF NOT
        # EXISTS` 出**完整现代形状** —— 表整个缺失时列才存在；表已存在时 CREATE 是空操作，
        # 后面的 ADD COLUMN 由「对象已存在就跳过」的幂等规则接住（旧库半截迁移的自愈同理）。
        # 编号必须 > 当前最大号（29），这样任何存量库都**必然**会跑到它一次。
        30,
        [
            # --- 实例归属（迁移 29 的核心对象）-----------------------------
            """
            CREATE TABLE IF NOT EXISTS instances (
                instance_id    TEXT PRIMARY KEY,
                pid            INTEGER,
                host           TEXT,
                started_at     TEXT NOT NULL,
                last_heartbeat TEXT NOT NULL,
                exited_at      TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_instances_heartbeat ON instances(last_heartbeat)",
            """
            CREATE TABLE IF NOT EXISTS record_owners (
                record_type TEXT NOT NULL,
                record_id   TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                PRIMARY KEY (record_type, record_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_record_owners_instance ON record_owners(instance_id)",
            # --- turn_journal：队列台账 + 归属列 ---------------------------
            """
            CREATE TABLE IF NOT EXISTS turn_journal (
                turn_id         TEXT PRIMARY KEY,
                message         TEXT NOT NULL DEFAULT '',
                topic_id        TEXT,
                notify          INTEGER NOT NULL DEFAULT 0,
                status          TEXT NOT NULL DEFAULT 'queued',
                created_at      TEXT NOT NULL,
                started_at      TEXT,
                ended_at        TEXT,
                updated_at      TEXT NOT NULL,
                reason          TEXT,
                user_message_id TEXT,
                recovered_at    TEXT,
                recovered_by    TEXT,
                owner_instance_id TEXT
            )
            """,
            "ALTER TABLE turn_journal ADD COLUMN owner_instance_id TEXT",
            "CREATE INDEX IF NOT EXISTS idx_turn_journal_owner ON turn_journal(owner_instance_id)",
            # --- derived_tasks：归属 + 认领代次（迟到结果靠它被丢弃）--------
            """
            CREATE TABLE IF NOT EXISTS derived_tasks (
                id              TEXT PRIMARY KEY,
                kind            TEXT NOT NULL,
                fragment_id     TEXT NOT NULL,
                content_version INTEGER NOT NULL,
                state           TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                last_error      TEXT,
                run_after       TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                owner_instance_id TEXT,
                claim_generation INTEGER NOT NULL DEFAULT 0,
                UNIQUE (kind, fragment_id, content_version)
            )
            """,
            "ALTER TABLE derived_tasks ADD COLUMN owner_instance_id TEXT",
            "ALTER TABLE derived_tasks ADD COLUMN claim_generation INTEGER NOT NULL DEFAULT 0",
            # --- pending_approvals：审批归属 -------------------------------
            """
            CREATE TABLE IF NOT EXISTS pending_approvals (
                approval_id TEXT PRIMARY KEY,
                kind        TEXT NOT NULL,
                payload     TEXT NOT NULL DEFAULT '{}',
                turn_id     TEXT,
                session_id  TEXT,
                created_at  TEXT NOT NULL,
                expires_at  TEXT,
                status      TEXT NOT NULL DEFAULT 'pending',
                resolved_at TEXT,
                owner_instance_id TEXT
            )
            """,
            "ALTER TABLE pending_approvals ADD COLUMN owner_instance_id TEXT",
            # --- knowledge：版本链身份列 -----------------------------------
            # 这里只建列，**不回填**（回填由读写侧的适配层负责）：历史库可能有同链
            # 重复 active，在本迁移里回填或建唯一索引会让迁移直接失败，与「保守保留
            # 原文与历史」冲突。
            """
            CREATE TABLE IF NOT EXISTS knowledge (
                id            TEXT PRIMARY KEY,
                category      TEXT NOT NULL CHECK (category IN
                              ('user_profile','agent_self','goal','general_fact','tool_experience')),
                state         TEXT NOT NULL CHECK (state IN
                              ('draft','pending_review','verified','active','expired','revoked')),
                content       TEXT NOT NULL,
                supersedes_id TEXT REFERENCES knowledge(id),
                topic_id      TEXT REFERENCES nodes(id),
                entity_ids    TEXT NOT NULL DEFAULT '[]',
                provenance    TEXT NOT NULL DEFAULT '{}',
                confidence    REAL,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                activated_at  TEXT,
                expired_at    TEXT,
                export        INTEGER NOT NULL DEFAULT 0,
                node_ids      TEXT NOT NULL DEFAULT '[]',
                chain_id      TEXT,
                version       INTEGER NOT NULL DEFAULT 1
            )
            """,
            "ALTER TABLE knowledge ADD COLUMN chain_id TEXT",
            "ALTER TABLE knowledge ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chain ON knowledge(chain_id, version)",
            # --- entity_cards：人工纠正保护（revision / field_meta）---------
            """
            CREATE TABLE IF NOT EXISTS entity_cards (
                id         TEXT PRIMARY KEY,
                node_id    TEXT REFERENCES nodes(id),
                name       TEXT NOT NULL,
                aliases    TEXT NOT NULL DEFAULT '[]',
                kind       TEXT,
                summary    TEXT,
                attributes TEXT NOT NULL DEFAULT '[]',
                state      TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                revision   INTEGER NOT NULL DEFAULT 0,
                field_meta TEXT NOT NULL DEFAULT '{}'
            )
            """,
            "ALTER TABLE entity_cards ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE entity_cards ADD COLUMN field_meta TEXT NOT NULL DEFAULT '{}'",
        ],
    ),
    (
        31,
        [
            # 附件（见 services/attachments.py）：≤100_000_000 字节存独立副本，> 只记引用。
            # 以前完全没有附件能力：用户给了路径，模型只能靠文件名猜内容。
            # 本表只记**事实**：保存方式（copy/reference）、位置、大小、摘要、
            # 以及它到底处于什么状态（prepared/ready/failed/cancelled/missing/changed）。
            # 副本落在 <QIO_DATA_DIR>/attachments/<yyyy>/<mm>/，用户原文件永不被移动或删除。
            """
            CREATE TABLE IF NOT EXISTS attachments (
                id            TEXT PRIMARY KEY,
                message_id    TEXT,
                turn_id       TEXT,
                topic_id      TEXT,
                kind          TEXT NOT NULL,
                original_name TEXT NOT NULL,
                stored_path   TEXT,
                source_path   TEXT,
                size_bytes    INTEGER NOT NULL DEFAULT 0,
                mtime         REAL,
                sha256        TEXT,
                state         TEXT NOT NULL,
                error         TEXT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_attachments_turn ON attachments(turn_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_message ON attachments(message_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_topic ON attachments(topic_id, state)",
        ],
    ),
    (        # 来源线原编号 27（attachments.source_attachment_id）。集成时改号为 32，理由同上：
        # 必须排在 main 已知最大号 30 之后，否则高版本存量库会整段跳过这一列。

        32,
        [
            # R4 问题二：重试复用原轮附件时，新记录要指回源行（新 id + 复用已保存副本，
            # 原行归属与历史不变）。只追加一列，不改历史迁移；老库既有行的值为 NULL。
            "ALTER TABLE attachments ADD COLUMN source_attachment_id TEXT",
        ],
    ),
    (        # 来源线原编号 28（turn_journal 结束事实三列）。集成时改号为 33，理由同上。

        33,
        [
            # R4 S6：TURN_END 的结束事实（reason_code / stopped_by / actions）以前没有落库，
            # 刷新或换设备后失败轮的「重试」入口就没了（前端只能靠本机留痕兜底）。
            # 只追加三列，不改历史迁移；旧行的三列为 NULL（= 没有事实，界面按旧行为）。
            "ALTER TABLE turn_journal ADD COLUMN reason_code TEXT",
            "ALTER TABLE turn_journal ADD COLUMN stopped_by TEXT",
            "ALTER TABLE turn_journal ADD COLUMN actions TEXT",
        ],
    ),
    (
        # 集成补偿迁移（编号 34 = 当前最大号 33 + 1）：把两条线各自的对象**一起**补齐。
        #
        # 为什么需要：main 的补偿迁移 30 只覆盖实例归属那一批对象；本次集成新引入的
        # 附件与轮次结束事实（迁移 31/32/33）同样处在「版本号可能已推进、对象却缺失」的
        # 风险面上（高版本存量库被半截迁移碰过，或对象被手改弄丢）。这里把两批对象的幂等
        # 语句合并重放一次：只建对象，不 DROP / DELETE / UPDATE 任何用户数据。
        #
        # 顺序要求同迁移 30：每条 ALTER 之前先 CREATE 出完整现代形状（表整个缺失时列才在；
        # 表已存在时 CREATE 是空操作，后面的 ADD COLUMN 由「列已存在就跳过」的幂等规则接住）。
        # `storage/migrate.py` 的 verify_required_objects() 在迁移序列跑完后按对象复核，
        # 缺了就重放这一条，仍缺就抛 SchemaIncompleteError（不静默放过）。
        34,
        [
            # --- 实例归属（迁移 29 的核心对象）-----------------------------
            """
            CREATE TABLE IF NOT EXISTS instances (
                instance_id    TEXT PRIMARY KEY,
                pid            INTEGER,
                host           TEXT,
                started_at     TEXT NOT NULL,
                last_heartbeat TEXT NOT NULL,
                exited_at      TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_instances_heartbeat ON instances(last_heartbeat)",
            """
            CREATE TABLE IF NOT EXISTS record_owners (
                record_type TEXT NOT NULL,
                record_id   TEXT NOT NULL,
                instance_id TEXT NOT NULL,
                PRIMARY KEY (record_type, record_id)
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_record_owners_instance ON record_owners(instance_id)",
            # --- turn_journal：队列台账 + 归属列 ---------------------------
            """
            CREATE TABLE IF NOT EXISTS turn_journal (
                turn_id         TEXT PRIMARY KEY,
                message         TEXT NOT NULL DEFAULT '',
                topic_id        TEXT,
                notify          INTEGER NOT NULL DEFAULT 0,
                status          TEXT NOT NULL DEFAULT 'queued',
                created_at      TEXT NOT NULL,
                started_at      TEXT,
                ended_at        TEXT,
                updated_at      TEXT NOT NULL,
                reason          TEXT,
                user_message_id TEXT,
                recovered_at    TEXT,
                recovered_by    TEXT,
                owner_instance_id TEXT
            )
            """,
            "ALTER TABLE turn_journal ADD COLUMN owner_instance_id TEXT",
            "CREATE INDEX IF NOT EXISTS idx_turn_journal_owner ON turn_journal(owner_instance_id)",
            # --- derived_tasks：归属 + 认领代次（迟到结果靠它被丢弃）--------
            """
            CREATE TABLE IF NOT EXISTS derived_tasks (
                id              TEXT PRIMARY KEY,
                kind            TEXT NOT NULL,
                fragment_id     TEXT NOT NULL,
                content_version INTEGER NOT NULL,
                state           TEXT NOT NULL DEFAULT 'pending',
                attempts        INTEGER NOT NULL DEFAULT 0,
                last_error      TEXT,
                run_after       TEXT,
                created_at      TEXT NOT NULL,
                updated_at      TEXT NOT NULL,
                owner_instance_id TEXT,
                claim_generation INTEGER NOT NULL DEFAULT 0,
                UNIQUE (kind, fragment_id, content_version)
            )
            """,
            "ALTER TABLE derived_tasks ADD COLUMN owner_instance_id TEXT",
            "ALTER TABLE derived_tasks ADD COLUMN claim_generation INTEGER NOT NULL DEFAULT 0",
            # --- pending_approvals：审批归属 -------------------------------
            """
            CREATE TABLE IF NOT EXISTS pending_approvals (
                approval_id TEXT PRIMARY KEY,
                kind        TEXT NOT NULL,
                payload     TEXT NOT NULL DEFAULT '{}',
                turn_id     TEXT,
                session_id  TEXT,
                created_at  TEXT NOT NULL,
                expires_at  TEXT,
                status      TEXT NOT NULL DEFAULT 'pending',
                resolved_at TEXT,
                owner_instance_id TEXT
            )
            """,
            "ALTER TABLE pending_approvals ADD COLUMN owner_instance_id TEXT",
            # --- knowledge：版本链身份列 -----------------------------------
            # 这里只建列，**不回填**（回填由读写侧的适配层负责）：历史库可能有同链
            # 重复 active，在本迁移里回填或建唯一索引会让迁移直接失败，与「保守保留
            # 原文与历史」冲突。
            """
            CREATE TABLE IF NOT EXISTS knowledge (
                id            TEXT PRIMARY KEY,
                category      TEXT NOT NULL CHECK (category IN
                              ('user_profile','agent_self','goal','general_fact','tool_experience')),
                state         TEXT NOT NULL CHECK (state IN
                              ('draft','pending_review','verified','active','expired','revoked')),
                content       TEXT NOT NULL,
                supersedes_id TEXT REFERENCES knowledge(id),
                topic_id      TEXT REFERENCES nodes(id),
                entity_ids    TEXT NOT NULL DEFAULT '[]',
                provenance    TEXT NOT NULL DEFAULT '{}',
                confidence    REAL,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                activated_at  TEXT,
                expired_at    TEXT,
                export        INTEGER NOT NULL DEFAULT 0,
                node_ids      TEXT NOT NULL DEFAULT '[]',
                chain_id      TEXT,
                version       INTEGER NOT NULL DEFAULT 1
            )
            """,
            "ALTER TABLE knowledge ADD COLUMN chain_id TEXT",
            "ALTER TABLE knowledge ADD COLUMN version INTEGER NOT NULL DEFAULT 1",
            "CREATE INDEX IF NOT EXISTS idx_knowledge_chain ON knowledge(chain_id, version)",
            # --- entity_cards：人工纠正保护（revision / field_meta）---------
            """
            CREATE TABLE IF NOT EXISTS entity_cards (
                id         TEXT PRIMARY KEY,
                node_id    TEXT REFERENCES nodes(id),
                name       TEXT NOT NULL,
                aliases    TEXT NOT NULL DEFAULT '[]',
                kind       TEXT,
                summary    TEXT,
                attributes TEXT NOT NULL DEFAULT '[]',
                state      TEXT NOT NULL DEFAULT 'active' CHECK (state IN ('active','archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                revision   INTEGER NOT NULL DEFAULT 0,
                field_meta TEXT NOT NULL DEFAULT '{}'
            )
            """,
            "ALTER TABLE entity_cards ADD COLUMN revision INTEGER NOT NULL DEFAULT 0",
            "ALTER TABLE entity_cards ADD COLUMN field_meta TEXT NOT NULL DEFAULT '{}'",

            # --- 集成新增对象：附件与轮次结束事实（迁移 31/32/33）--------------
            """
            CREATE TABLE IF NOT EXISTS attachments (
                id            TEXT PRIMARY KEY,
                message_id    TEXT,
                turn_id       TEXT,
                topic_id      TEXT,
                kind          TEXT NOT NULL,
                original_name TEXT NOT NULL,
                stored_path   TEXT,
                source_path   TEXT,
                size_bytes    INTEGER NOT NULL DEFAULT 0,
                mtime         REAL,
                sha256        TEXT,
                state         TEXT NOT NULL,
                error         TEXT,
                created_at    TEXT NOT NULL,
                updated_at    TEXT NOT NULL,
                source_attachment_id TEXT
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_attachments_turn ON attachments(turn_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_message ON attachments(message_id)",
            "CREATE INDEX IF NOT EXISTS idx_attachments_topic ON attachments(topic_id, state)",
            "ALTER TABLE attachments ADD COLUMN source_attachment_id TEXT",
            "ALTER TABLE turn_journal ADD COLUMN reason_code TEXT",
            "ALTER TABLE turn_journal ADD COLUMN stopped_by TEXT",
            "ALTER TABLE turn_journal ADD COLUMN actions TEXT",
        ],
    ),
]


# ── 互动模式（来源线原编号 26；集成时改号 35，2026-10-11）──────────────────
# 为什么改号：main 的历史迁移已到 34，而 apply_migrations **只按版本号前进**
# （target <= 已记录版本 就整段跳过）。沿用 26 会被任何 main 存量库整段跳过，
# 结果是互动接口缺表。互动对象的 SQL 与语义**逐字保留**来源线，只改编号。
# 表语义见 docs/interactive-mode-contract.md。
_INTERACTIVE_DDL: list[str] = [
            # 互动模式第一阶段：板面、材料 / 注释卡片、组、关系链接、状态快照、
            # 提交记录、QIO 意图与草稿。
            #
            # 语义见 docs/interactive-mode-contract.md：板面状态是一份 JSON 文档，
            # 这里只保存必须落库的事实（最新状态 / 快照 / 提交 / 意图 / 草稿）；
            # 组顺序、可见范围这类判定放在应用层，不用 SQL 表达。
            """
            CREATE TABLE IF NOT EXISTS boards (
                id         TEXT PRIMARY KEY,
                title      TEXT NOT NULL DEFAULT '互动板面',
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                meta       TEXT NOT NULL DEFAULT '{}'
            )
            """,
            # 最新板面状态：每完成一次操作就自动写一次（保存不调用 QIO）
            """
            CREATE TABLE IF NOT EXISTS board_states (
                board_id   TEXT PRIMARY KEY REFERENCES boards(id),
                seq        INTEGER NOT NULL DEFAULT 0,
                state      TEXT NOT NULL DEFAULT '{}',
                reason     TEXT NOT NULL DEFAULT 'op',
                updated_at TEXT NOT NULL
            )
            """,
            # 状态快照：撤销 / 重做与「撤回任务改动」的依据
            """
            CREATE TABLE IF NOT EXISTS board_state_snapshots (
                id         TEXT PRIMARY KEY,
                board_id   TEXT NOT NULL REFERENCES boards(id),
                seq        INTEGER NOT NULL,
                state      TEXT NOT NULL,
                reason     TEXT NOT NULL DEFAULT 'op',
                created_at TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_board_snapshots_board"
            " ON board_state_snapshots(board_id, seq)",
            # 文字草稿：输入过程中保存的未提交文字（草稿不是提交内容）
            """
            CREATE TABLE IF NOT EXISTS board_drafts (
                board_id   TEXT PRIMARY KEY REFERENCES boards(id),
                drafts     TEXT NOT NULL DEFAULT '{}',
                updated_at TEXT NOT NULL
            )
            """,
            # 提交：before / after 均限于**本次允许查看的范围**
            """
            CREATE TABLE IF NOT EXISTS board_submissions (
                id           TEXT PRIMARY KEY,
                board_id     TEXT NOT NULL REFERENCES boards(id),
                seq          INTEGER NOT NULL,
                status       TEXT NOT NULL,
                before_state TEXT NOT NULL DEFAULT '{}',
                after_state  TEXT NOT NULL DEFAULT '{}',
                visible      TEXT NOT NULL DEFAULT '{}',
                expressions  TEXT NOT NULL DEFAULT '[]',
                baseline     TEXT NOT NULL DEFAULT '{}',
                delivery     TEXT NOT NULL DEFAULT '{}',
                content_hash TEXT NOT NULL DEFAULT '',
                error        TEXT,
                created_at   TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_board_submissions_board"
            " ON board_submissions(board_id, seq)",
            # 未提交的有效改动（每次保存后重算，供界面显示；它不进 QIO）
            """
            CREATE TABLE IF NOT EXISTS board_pending (
                board_id     TEXT PRIMARY KEY REFERENCES boards(id),
                baseline_seq INTEGER,
                expressions  TEXT NOT NULL DEFAULT '[]',
                updated_at   TEXT NOT NULL
            )
            """,
            # QIO 意图 / 任务：预览、影响说明、依赖、进度、已应用与撤回记录
            """
            CREATE TABLE IF NOT EXISTS board_intents (
                id             TEXT PRIMARY KEY,
                board_id       TEXT NOT NULL REFERENCES boards(id),
                submission_id  TEXT,
                title          TEXT NOT NULL,
                summary        TEXT NOT NULL DEFAULT '',
                status         TEXT NOT NULL,
                preview        TEXT NOT NULL DEFAULT '{}',
                impact         TEXT NOT NULL DEFAULT '{}',
                depends_on     TEXT NOT NULL DEFAULT '[]',
                conflicts_with TEXT NOT NULL DEFAULT '[]',
                conflict_key   TEXT NOT NULL DEFAULT '',
                material_refs  TEXT NOT NULL DEFAULT '[]',
                progress       TEXT NOT NULL DEFAULT '{}',
                applied        TEXT NOT NULL DEFAULT '{}',
                revert         TEXT NOT NULL DEFAULT '{}',
                reason         TEXT NOT NULL DEFAULT '',
                demo           INTEGER NOT NULL DEFAULT 0,
                created_at     TEXT NOT NULL,
                updated_at     TEXT NOT NULL
            )
            """,
            "CREATE INDEX IF NOT EXISTS idx_board_intents_board"
            " ON board_intents(board_id, created_at)",
]

MIGRATIONS.append((35, list(_INTERACTIVE_DDL)))

# 补偿入口（新，36）：迁移 34 的全部语句 + 互动对象。34 已发布到 main、原样保留；
# 这里只把「缺对象时重放哪一条」指向一条覆盖更全的新迁移，避免手抄 34 的语句。
MIGRATIONS.append(
    (
        36,
        [stmt for target, stmts in MIGRATIONS if target == 34 for stmt in stmts]
        + list(_INTERACTIVE_DDL),
    )
)



# ── 互动模式：真实模型理解与真实执行（迁移 37，2026-10-11 第九轮）──────────
# 只追加，不改历史迁移。语义见 docs/interactive-mode-contract.md §14。
_INTERACTIVE_REAL_MODEL_DDL: list[str] = [
    # 一次提交对应一条理解请求：受理身份、冻结快照、材料版本、模型输出与校验结果。
    # 受理（accepted）与理解（understanding → understood / needs_clarification /
    # no_action / failed）分开记录，重试从这里的 snapshot 恢复，不重读板面。
    """
    CREATE TABLE IF NOT EXISTS board_understanding (
        id            TEXT PRIMARY KEY,
        board_id      TEXT NOT NULL REFERENCES boards(id),
        submission_id TEXT,
        request_id    TEXT NOT NULL,
        status        TEXT NOT NULL,
        stage         TEXT NOT NULL DEFAULT '',
        progress      TEXT NOT NULL DEFAULT '{}',
        snapshot      TEXT NOT NULL DEFAULT '{}',
        context       TEXT NOT NULL DEFAULT '{}',
        materials     TEXT NOT NULL DEFAULT '[]',
        output        TEXT NOT NULL DEFAULT '{}',
        validation    TEXT NOT NULL DEFAULT '{}',
        memory        TEXT NOT NULL DEFAULT '[]',
        error         TEXT,
        attempt       INTEGER NOT NULL DEFAULT 1,
        adapter       TEXT NOT NULL DEFAULT '',
        created_at    TEXT NOT NULL,
        updated_at    TEXT NOT NULL,
        started_at    TEXT,
        finished_at   TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_board_understanding_board"
    " ON board_understanding(board_id, created_at)",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_board_understanding_request"
    " ON board_understanding(request_id)",
    "CREATE INDEX IF NOT EXISTS idx_board_understanding_submission"
    " ON board_understanding(submission_id)",
    # 一次真实执行尝试：批准时建立，实际执行板面操作并逐步落 checkpoint。
    # 迟到结果靠 (id, attempt, owner_instance_id) 核对后丢弃。
    """
    CREATE TABLE IF NOT EXISTS board_executions (
        id                TEXT PRIMARY KEY,
        intent_id         TEXT NOT NULL,
        board_id          TEXT NOT NULL REFERENCES boards(id),
        attempt           INTEGER NOT NULL DEFAULT 1,
        status            TEXT NOT NULL,
        plan              TEXT NOT NULL DEFAULT '{}',
        steps             TEXT NOT NULL DEFAULT '[]',
        checkpoints       TEXT NOT NULL DEFAULT '[]',
        result            TEXT NOT NULL DEFAULT '{}',
        error             TEXT,
        owner_instance_id TEXT,
        created_at        TEXT NOT NULL,
        updated_at        TEXT NOT NULL,
        started_at        TEXT,
        finished_at       TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_board_executions_intent"
    " ON board_executions(intent_id, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_board_executions_board"
    " ON board_executions(board_id, created_at)",
    # 意图补上「目标 / 预期结果 / 具体板面操作 / 依据版本 / 稳定身份 / 理解来源」。
    # 列有默认值，历史行不受影响。
    "ALTER TABLE board_intents ADD COLUMN goal TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE board_intents ADD COLUMN expected TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE board_intents ADD COLUMN operations TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE board_intents ADD COLUMN basis TEXT NOT NULL DEFAULT '[]'",
    "ALTER TABLE board_intents ADD COLUMN intent_key TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE board_intents ADD COLUMN understanding_id TEXT NOT NULL DEFAULT ''",
]

MIGRATIONS.append((37, list(_INTERACTIVE_REAL_MODEL_DDL)))

# 补偿入口（新，38）：迁移 36 的全部语句 + 本轮新增对象。
# 36 已并入 main、原样保留；这里只把「缺对象时重放哪一条」指向覆盖更全的新迁移。
MIGRATIONS.append(
    (
        38,
        [stmt for target, stmts in MIGRATIONS if target == 36 for stmt in stmts]
        + list(_INTERACTIVE_REAL_MODEL_DDL),
    )
)

# ── 稳定提交请求身份（迁移 39，2026-10-11 整合轮）────────────────────────────
# 契约：docs/integration-contract-20261011.md §1.2。只追加，不改历史迁移。
#
# 为什么需要：前端在发出提交**之前**生成 clientRequestId，随请求送到服务端。
# 服务端按 (board_id, client_request_id) 认这一次提交请求：
#   * 同身份重试 → 直接返回原记录事实（不落新行、不新建理解请求、不调模型）；
#   * 同身份但内容不同 → 按冲突拒绝（HTTP 409，不改基准、不调模型）；
#   * 空串 = 旧客户端，不参与幂等（历史行与旧请求默认 ''）。
#
# 唯一索引必须是**部分索引**（`client_request_id <> ''`）：SQLite 里 NULL 互不相等，
# 但空串彼此相等 —— 不加谓词的话同一块板面的第二行「旧客户端提交」就会被唯一约束
# 挡住，这是对既有行为的回退。
_SUBMISSION_IDENTITY_DDL: list[str] = [
    "ALTER TABLE board_submissions ADD COLUMN client_request_id TEXT NOT NULL DEFAULT ''",
    "CREATE UNIQUE INDEX IF NOT EXISTS idx_board_submissions_client_request"
    " ON board_submissions(board_id, client_request_id) WHERE client_request_id <> ''",
]

MIGRATIONS.append((39, list(_SUBMISSION_IDENTITY_DDL)))

# 补偿入口（新，40）：迁移 38 的全部语句 + 39 的新对象。
# 38 已交付、原样保留；这里只把「缺对象时重放哪一条」指向覆盖更全的新迁移，
# 与 36 / 38 的追加方式一致（不手抄历史语句）。
MIGRATIONS.append(
    (
        40,
        [stmt for target, stmts in MIGRATIONS if target == 38 for stmt in stmts]
        + list(_SUBMISSION_IDENTITY_DDL),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0] if MIGRATIONS else 0

# ── 卡片内预览（迁移 41/42，2026-10-12）──────────────────────────────────────
# 契约：docs/superpowers/plans/2026-10-12-unified-cards-media-preview-contract.md §3.4。
# 只追加，不改历史迁移。
#
# 为什么缓存要按 (attachment_id, version, recipe) 做主键：
# 预览是「看」，不是「已理解」—— 但它同样是**可重复的计算**。附件被改过（版本变了）
# 或转换配方变了（recipe 变了）时，旧结果对新版本就是错的，必须重算。
# 主键连版本一起，旧结果**没有位置**写到新版本上；迟到的工作线程也只能撞主键失败。
_PREVIEW_CACHE_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS attachment_previews (
      attachment_id TEXT NOT NULL,
      version TEXT NOT NULL,
      kind TEXT NOT NULL DEFAULT '',
      recipe INTEGER NOT NULL DEFAULT 0,
      status TEXT NOT NULL DEFAULT 'ready',
      reason TEXT NOT NULL DEFAULT '',
      truncated INTEGER NOT NULL DEFAULT 0,
      payload TEXT NOT NULL DEFAULT '{}',
      bytes INTEGER NOT NULL DEFAULT 0,
      created_at TEXT NOT NULL,
      PRIMARY KEY (attachment_id, version, recipe)
    )
    """,
]

# 板面卡片的预览阅读位置：按 (board_id, card_id) 一行，行内存 attachment_id + version。
# 位置**只在前端内存与这张表里**，永远不写回板面状态（契约 §3.6：展开/翻页/缩放
# 都不产生表达与意图）。
_PREVIEW_POSITION_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS board_preview_state (
      board_id TEXT NOT NULL,
      card_id TEXT NOT NULL,
      attachment_id TEXT NOT NULL DEFAULT '',
      version TEXT NOT NULL DEFAULT '',
      position TEXT NOT NULL DEFAULT '{}',
      updated_at TEXT NOT NULL,
      PRIMARY KEY (board_id, card_id)
    )
    """
]

MIGRATIONS.append((41, list(_PREVIEW_CACHE_DDL)))
MIGRATIONS.append((42, list(_PREVIEW_POSITION_DDL)))

# 补偿入口（新，43）：迁移 40 的全部语句 + 本轮新增的 41/42 对象。
# 40 已交付、原样保留；这里只把「缺对象时重放哪一条」指向覆盖更全的新迁移，
# 与 36 / 38 / 40 的追加方式一致（不手抄历史语句）。
MIGRATIONS.append(
    (
        43,
        [stmt for target, stmts in MIGRATIONS if target == 40 for stmt in stmts]
        + list(_PREVIEW_CACHE_DDL)
        + list(_PREVIEW_POSITION_DDL),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0] if MIGRATIONS else 0

# `storage/migrate.py` 的补偿入口：`REQUIRED_OBJECTS` 缺失时**重放这一条**。
# 用编号固定引用（不是「最后一条」）：以后追加迁移不会把它挤掉。
# 整合轮（2026-10-11）编号为 40：= 迁移 38 的全部语句 + 提交身份对象（39）。
# 卡片内预览轮（2026-10-12）编号为 43：= 迁移 40 的全部语句 + 41（预览缓存）
# + 42（板面预览位置）。
COMPENSATION_VERSION = 43

# ── 阶段一（P1）：提示词 / 消息组装 / 记忆记录基础（2026-10-21）──────────────
# 契约：docs/qio-refactor-contract.md §8。只追加，不改历史迁移语义。
# 迁移 44（B 线）：滚动摘要覆盖位置 / 输入版本持久化（agents/memory/rolling.py 使用）。
from agent.storage.migration_p1_b import MIGRATION as _P1_B_MIGRATION  # noqa: E402

MIGRATIONS.append(_P1_B_MIGRATION)

# 补偿入口（新，45）：迁移 43 的全部语句 + 44 新增列。
# 与 36 / 38 / 40 / 43 的追加方式一致（不手抄历史语句）。
MIGRATIONS.append(
    (
        45,
        [stmt for target, stmts in MIGRATIONS if target == 43 for stmt in stmts]
        + list(_P1_B_MIGRATION[1]),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
COMPENSATION_VERSION = 45

# ── 阶段二（P2）：独立后台维护 / 记忆待确认 / 安全恢复（2026-10-21）──────────
# 契约：docs/qio-refactor-contract.md §12.7。只追加，不改历史迁移语义。
# 迁移 46（A 线）：变化日志 / 调度状态 / 成功用户 turn 去重。
# 迁移 47（B 线）：维护批次 / 事项 / 操作记录。
from agent.storage.migration_p2_a import MIGRATION as _P2_A_MIGRATION  # noqa: E402
from agent.storage.migration_p2_b import MIGRATION as _P2_B_MIGRATION  # noqa: E402

MIGRATIONS.append(_P2_A_MIGRATION)
MIGRATIONS.append(_P2_B_MIGRATION)

# 补偿入口（新，48）：迁移 45 的全部语句 + 46 + 47。
# 与 36 / 38 / 40 / 43 / 45 的追加方式一致（不手抄历史语句）。
#
# 基础表补建：REQUIRED_OBJECTS 里的列（例如第一阶段加入的 fragments.rolling_*）
# 要求补偿里同时存在对应表的 CREATE TABLE IF NOT EXISTS；否则「整张基础表被删」
# 时只能发现缺失、补不回来（test_main_closeout_migration_objects 会判红）。
# 这里补 fragments 的现代形状（迁移 1 + 后续 ADD COLUMN 的合集）。
_P2_BASE_RECOVERY_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS fragments (
        id               TEXT PRIMARY KEY,
        topic_id         TEXT NOT NULL,
        start_message_id TEXT,
        end_message_id   TEXT,
        summary          TEXT,
        summary_model    TEXT,
        summary_version  INTEGER NOT NULL DEFAULT 0,
        created_at       TEXT NOT NULL,
        closed_at        TEXT,
        meta             TEXT NOT NULL DEFAULT '{}',
        source_fragment_id TEXT,
        relation_type      TEXT,
        boundary_reason    TEXT,
        same_stage         INTEGER,
        content_version    INTEGER NOT NULL DEFAULT 0,
        rolling_covered_message_id TEXT,
        rolling_covered_count INTEGER NOT NULL DEFAULT 0,
        rolling_input_version TEXT,
        rolling_updated_at    TEXT
    )
    """,
]

MIGRATIONS.append(
    (
        48,
        list(_P2_BASE_RECOVERY_DDL)
        + [stmt for target, stmts in MIGRATIONS if target == 45 for stmt in stmts]
        + list(_P2_A_MIGRATION[1])
        + list(_P2_B_MIGRATION[1]),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
COMPENSATION_VERSION = 48

# ── 阶段三（P3）：互动模式接入完整主循环（2026-10-21）──────────────────────────
# 契约：docs/qio-refactor-contract.md §13.7。只追加，不改历史迁移语义。
# 迁移 49（A 线）：提交—主循环 turn 绑定 / 等待事项 / 续作恢复。
# 迁移 50（B 线）：意图版本与授权快照 / 权威操作账本。
from agent.storage.migration_p3_a import MIGRATION as _P3_A_MIGRATION  # noqa: E402
from agent.storage.migration_p3_b import MIGRATION as _P3_B_MIGRATION  # noqa: E402

MIGRATIONS.append(_P3_A_MIGRATION)
MIGRATIONS.append(_P3_B_MIGRATION)

# 补偿入口（新，51）：迁移 48 的全部语句 + 49 + 50。
MIGRATIONS.append(
    (
        51,
        [stmt for target, stmts in MIGRATIONS if target == 48 for stmt in stmts]
        + list(_P3_A_MIGRATION[1])
        + list(_P3_B_MIGRATION[1]),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
COMPENSATION_VERSION = 51

# ── R9：统一授权 / 源文件引用（2026-10-22）──────────────────────────────────
# 契约：docs/r9-contracts.md §6、§9、§10。只追加，不改历史迁移语义。
# 迁移 52：附件源文件引用（来源/归属/文件身份/内容摘要/作为互动材料/迁移审计）。
# 迁移 53：审批生命周期 v2（可恢复操作/状态机/原子领取/三次确认/审计）。
from agent.storage.migration_r9_approvals import MIGRATION as _R9_APPROVAL  # noqa: E402
from agent.storage.migration_r9_attachments import MIGRATION as _R9_ATTACH  # noqa: E402

from agent.storage.migration_r9f_review_origins import MIGRATION as _R9F_REVIEW  # noqa: E402
from agent.storage.migration_r9g_requirement_binding import MIGRATION as _R9G_BINDING  # noqa: E402

from agent.storage.migration_r9h_limits import MIGRATION as _R9H_LIMITS  # noqa: E402
from agent.storage.migration_r9h2_identity import (  # noqa: E402
    COMPENSATION_STATEMENTS as _R9H2_IDENTITY_ADDITIVE,
)
from agent.storage.migration_r9h2_identity import MIGRATION as _R9H2_IDENTITY  # noqa: E402
from agent.storage.migration_r9h3_review_records import MIGRATION as _R9H3_REVIEW_RECORDS  # noqa: E402
from agent.storage.migration_r9h4_identity_birth import MIGRATION as _R9H4_IDENTITY_BIRTH  # noqa: E402

MIGRATIONS.append(_R9_ATTACH)
MIGRATIONS.append(_R9_APPROVAL)
MIGRATIONS.append(_R9F_REVIEW)
MIGRATIONS.append(_R9G_BINDING)

# 补偿入口（新，58）：补偿 51 的全部语句 + 52 附件 + 53 审批 v2 + 55 审查/来源
# + 57 要求绑定。按对象复核时任一必需对象缺失都会重放这里；必须完整覆盖，
# 不能只抄最近一条迁移（否则存量库丢表/丢列时补不回来）。
def _dedupe_statements(statements):
    seen = set()
    result = []
    for statement in statements:
        key = str(statement)
        if key in seen:
            continue
        seen.add(key)
        result.append(statement)
    return result


MIGRATIONS.append(
    (
        58,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 51 for stmt in stmts]
            + list(_R9_ATTACH[1])
            + list(_R9_APPROVAL[1])
            + list(_R9F_REVIEW[1])
            + list(_R9G_BINDING[1])
        ),
    )
)

MIGRATIONS.append(_R9H_LIMITS)

# 补偿入口（新，60）：补偿 58 的全部语句 + 迁移 59（结构化限制三列），去重。
# R9-H 契约 §6：SCHEMA_VERSION = COMPENSATION_VERSION = 60。
MIGRATIONS.append(
    (
        60,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 58 for stmt in stmts]
            + list(_R9H_LIMITS[1])
        ),
    )
)

MIGRATIONS.append(_R9H2_IDENTITY)

# 补偿入口（新，62）：补偿 60 的全部语句 + 迁移 61（内部数据身份登记 + 解析失败纠正），去重。
# R9-H2 契约 §4/§5：SCHEMA_VERSION = COMPENSATION_VERSION = 62。
MIGRATIONS.append(
    (
        62,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 60 for stmt in stmts]
            + list(_R9H2_IDENTITY_ADDITIVE)
        ),
    )
)

MIGRATIONS.append(_R9H3_REVIEW_RECORDS)

# 补偿入口（新，64）：补偿 62 的全部语句（追加 DDL），不重放迁移 63 的数据 UPDATE。
# R9-H3 契约 §3.3：SCHEMA_VERSION = COMPENSATION_VERSION = 64。
MIGRATIONS.append(
    (
        64,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 62 for stmt in stmts]
        ),
    )
)

MIGRATIONS.append(_R9H4_IDENTITY_BIRTH)

# 补偿入口（新，66）：补偿 64 的全部语句 + 迁移 65（birth_key），去重。
# R9-H4 契约 §8：SCHEMA_VERSION = COMPENSATION_VERSION = 66。
MIGRATIONS.append(
    (
        66,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 64 for stmt in stmts]
            + list(_R9H4_IDENTITY_BIRTH[1])
        ),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
COMPENSATION_VERSION = 66


# ── 三分支整合（2026-10-25）：对话页 v2 / 互动页 v2 的迁移改号接入 ─────────────
# 为什么改号：页面线原先把 task_feed 放在 55、把 P3-D 放在 56 + 补偿 57；R9 线已经
# 占用了 52/53/55/57 与 58..66，而 apply_migrations **只按版本号前进**：同号不同义
# 会让存量库静默跳过另一侧的对象（页面 55 库永远不会跑 R9 的 55；R9 66 库也不会有
# task_feed）。这里保留页面线原来的 SQL 定义作为 DDL 来源，只把**统一执行列表里的
# 编号**挪到 R9 链之后：
#   旧 55（task_feed / task_ack）                        → 新 67
#   旧 56（migration_p3_d：意图 Turn / 持久化重试）      → 新 69（模块内版本号同步改为 69）
# 每次新增迁移后仍追加一个补偿入口聚合此前全部语句（与 36/38/40/43/45/48/51/58/60/62/
# 64/66 的做法一致），使「版本号已登记但对象缺失」与「同源库跳过较低号迁移」两种情况
# 都能补齐 —— 双向补偿的落点就是 68（R9 66 + 页面 task_feed）与 70（再加 P3-D）。
_TASK_FEED_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS task_feed (
        id                TEXT PRIMARY KEY,
        source            TEXT NOT NULL,
        source_id         TEXT NOT NULL,
        title             TEXT NOT NULL DEFAULT '',
        origin            TEXT NOT NULL DEFAULT 'unknown',
        topic_id          TEXT,
        topic_title       TEXT,
        status            TEXT NOT NULL DEFAULT 'unknown',
        raw_status        TEXT NOT NULL DEFAULT '',
        executor          TEXT,
        summary           TEXT NOT NULL DEFAULT '',
        queued_at         TEXT,
        started_at        TEXT,
        finished_at       TEXT,
        duration_ms       INTEGER,
        requires_attention INTEGER NOT NULL DEFAULT 0,
        acknowledged_at   TEXT,
        output_preview    TEXT NOT NULL DEFAULT '',
        output_truncated  INTEGER NOT NULL DEFAULT 0,
        output_hint       TEXT NOT NULL DEFAULT '',
        actions           TEXT NOT NULL DEFAULT '[]',
        detail            TEXT NOT NULL DEFAULT '',
        instance_id       TEXT,
        updated_at        TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_task_feed_updated ON task_feed(updated_at DESC)",
    "CREATE INDEX IF NOT EXISTS idx_task_feed_source ON task_feed(source, source_id)",
    """
    CREATE TABLE IF NOT EXISTS task_ack (
        id                TEXT PRIMARY KEY,
        acknowledged_at   TEXT NOT NULL
    )
    """,
]

MIGRATIONS.append((67, list(_TASK_FEED_DDL)))

# 补偿入口（新，68）：迁移 66 的全部语句 + 迁移 67（页面线 task_feed / task_ack）。
# 双向补偿：R9 66 库升级后走 67/68 拿到页面对象；页面线库（cv 55 / i2 57）会整段跳过
# R9 的较低号迁移 —— i2 57 靠 58/60/62/64/66 把 R9 对象补齐，而 cv 55 的 57（R9-G）
# 先于 58 执行，必须靠主循环前的兼容修复（migrate.repair_branch_schema）先把 R9 对象
# 补出来（那条修复只重放补偿里的 CREATE/ALTER，不写版本号、不改数据）。
# 语句来源与 58/60/62/64/66 一致：纯追加 DDL；其中继承自 main 51 的
# INSERT OR IGNORE knowledge_maintenance_state 是幂等单行 seed（不覆盖已有行）。
MIGRATIONS.append(
    (
        68,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 66 for stmt in stmts]
            + list(_TASK_FEED_DDL)
        ),
    )
)

# ── 阶段三（P3-D）：意图显示位置 / 单意图有效 Turn / 持久化重试系列（2026-10-24）──────
# 契约：docs/interactive-page-v2-contract.md §6.1–§6.3。只追加，不改历史迁移。
# 模块 migration_p3_d.py 原编号 56 与 R9 的冻结号段相邻；为保持「统一执行列表按版本号
# 升序且同号不同义不存在」，这里把模块内容登记为 69（模块内 MIGRATION 版本号同步为 69）。
from agent.storage.migration_p3_d import MIGRATION as _P3_D_MIGRATION  # noqa: E402

MIGRATIONS.append((69, list(_P3_D_MIGRATION[1])))

# 补偿入口（新，70）：补偿 68 的全部语句 + 迁移 69（P3-D 的 display 列与重试系列）。
# 这也是统一补偿入口：REQUIRED_OBJECTS 与 COMPENSATION_VERSION 都以它为准。
# 与 66/68 同口径：纯追加 DDL（CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN），
# 另有 1 条继承自 main 51 的幂等 INSERT OR IGNORE（knowledge_maintenance_state 单行 seed）。
MIGRATIONS.append(
    (
        70,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 68 for stmt in stmts]
            + list(_P3_D_MIGRATION[1])
        ),
    )
)

# ── FU2-D（2026-10-26 后续修复轮）：子任务完成通知的持久化队列 ────────────────────
# 契约：_fixpm2/COMMON.md §4.4 / BRIEF-d.md。基线（373fda40）三个真实缺陷：
#   1) 纯内存 deque + MAX_PENDING_NOTIFICATIONS=200，超过时 popleft **静默丢弃**最早通知；
#   2) enqueue 就调用 TaskManager.mark_notified —— 把「入队」当成「已通知/已交付」；
#   3) 没有持久化：进程重启队列清空；take 之后崩溃丢该通知（已标 notified，无法补投）。
#
# 表设计（同 task_id 只一行 = INSERT OR IGNORE 幂等去重）：
#   task_id         主键（同一任务最多一条通知）
#   payload         JSON：通知事实（tool/status/outcome/status_label/preview/origin…）
#   origin          JSON：程序绑定的原任务上下文（turn_id / topic_id / goal_version）
#   created_at      入队时间（FIFO 依据；与 rowid 一起保证稳定顺序）
#   delivered_at    **唯一的「已交付」判据**：只有通知轮被 TurnManager 接受后才写
#   attempts        投递尝试次数（取出即 +1，失败保留待重试）
#   last_error      最近一次投递失败的真实原因（不静默）
#   last_attempt_at 最近一次尝试时间
_SUBTASK_NOTIFICATIONS_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS subtask_notifications (
        task_id         TEXT PRIMARY KEY,
        payload         TEXT NOT NULL,
        origin          TEXT NOT NULL DEFAULT '{}',
        created_at      TEXT NOT NULL,
        delivered_at    TEXT,
        attempts        INTEGER NOT NULL DEFAULT 0,
        last_error      TEXT,
        last_attempt_at TEXT
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_subtask_notifications_pending"
    " ON subtask_notifications(delivered_at, created_at)",
]

MIGRATIONS.append((71, list(_SUBTASK_NOTIFICATIONS_DDL)))

# 可修复列：REQUIRED_OBJECTS 只列「补偿能补回来」的对象（与既往约定一致）——
# 整表缺失时 CREATE TABLE 建出完整形状；表在但状态列丢了时 ADD COLUMN 补得回来；
# 主键/基础列被改这类形状损坏不伪装成可补偿项，留给按对象的告警与人判断。
_SUBTASK_NOTIFICATIONS_REPAIR_COLUMNS: list[str] = [
    "ALTER TABLE subtask_notifications ADD COLUMN delivered_at TEXT",
    "ALTER TABLE subtask_notifications ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE subtask_notifications ADD COLUMN last_error TEXT",
    "ALTER TABLE subtask_notifications ADD COLUMN last_attempt_at TEXT",
]

# 补偿入口（新，72）：补偿 70 的全部语句 + 迁移 71（通知表 / 索引）+ 可修复列。
# 与 66/68/70 同口径：纯追加 DDL（CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN），
# 不改写任何历史迁移与数据；SCHEMA_VERSION = COMPENSATION_VERSION = 72。
MIGRATIONS.append(
    (
        72,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 70 for stmt in stmts]
            + list(_SUBTASK_NOTIFICATIONS_DDL)
            + list(_SUBTASK_NOTIFICATIONS_REPAIR_COLUMNS)
        ),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
COMPENSATION_VERSION = 72

# ── 设置页改版（2026-10-28）：一 Key 多模型 / 用途分配 / 默认模型 ──────────────────
# 契约：_STG-COMMON.md §6/§7（B 实现，A/C 消费）。
#
# 为什么不再用 credentials.tags 表达用途：
#   基线把「这条 Key 用来干什么」塞在 tags 里，于是一把 Key 整体被某个用途占用；
#   同一把 Key 下不同模型无法分给不同用途，同名模型来自不同 Key 时也无法区分。
# 本轮拆成两张表：
#   credential_models = 「这条连接下已知的模型」（一把 Key 多个模型）；
#   model_usages      = 「用途 → (credential_id, model_id|null)」，model_id 为空 = 跟随默认。
# 默认模型放 settings 的 model.default 键（JSON），与「哪条连接是默认连接」分开：
#   前者回答「日常对话用哪一家的哪个模型」，后者沿用 credentials.is_default。
#
# 只追加、不删列、不改列、不搬密钥：credentials.default_model / tags 继续作为
# 兼容回退读（C 的用途解析在显式分配之后才回退到它们）。
_MODEL_CATALOG_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS credential_models (
        id                 TEXT PRIMARY KEY,
        credential_id      TEXT NOT NULL REFERENCES credentials(id) ON DELETE CASCADE,
        model_id           TEXT NOT NULL,
        display_name       TEXT,
        source             TEXT NOT NULL DEFAULT 'discovered',
        capabilities       TEXT NOT NULL DEFAULT '[]',
        verify_state       TEXT NOT NULL DEFAULT 'unverified',
        verified_at        TEXT,
        verify_error       TEXT,
        verify_fingerprint TEXT,
        context_window     INTEGER,
        discovered_at      TEXT NOT NULL,
        updated_at         TEXT NOT NULL,
        UNIQUE (credential_id, model_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS model_usages (
        id            TEXT PRIMARY KEY,
        usage_key     TEXT NOT NULL UNIQUE,
        credential_id TEXT REFERENCES credentials(id) ON DELETE CASCADE,
        model_id      TEXT,
        mode          TEXT NOT NULL DEFAULT 'inherit',
        updated_at    TEXT NOT NULL
    )
    """,
    # 按连接列模型（目录页与运行时解析都要按连接取）；按模型名检索（跨 Key 同名模型区分）。
    "CREATE INDEX IF NOT EXISTS idx_credential_models_credential"
    " ON credential_models(credential_id)",
    "CREATE INDEX IF NOT EXISTS idx_credential_models_model ON credential_models(model_id)",
    # usage_key 上的 UNIQUE 约束自带索引；再显式建一条同名索引，是为了让
    # REQUIRED_OBJECTS 能按**对象名**核对它（UNIQUE 约束的隐式索引名字不可依赖）。
    "CREATE INDEX IF NOT EXISTS idx_model_usages_usage_key ON model_usages(usage_key)",
]

# 回填（只跑一次，不放进补偿：补偿按既有契约只能是纯 DDL + 1 条幂等 seed）。
# 1) 每条凭据的 default_model → credential_models(source='legacy')；
# 2) tags → model_usages（显式指向「当时那条默认模型」，因为历史上这把 Key 就是整体
#    服务这些用途的；main-loop 同时展开为 main-chat + general-chat，见 usages.py）；
# 3) is_default=1 的那条 → settings 的 model.default 键。
#
# 三条边界（诚实优先）：
# * default_model 为空的旧凭据**不回填模型行**：基线兜底模型是运行时猜的
#   （providers.resolve_model），迁移里不复制猜测值 —— 猜错就是把内容发给没选过的模型；
#   这类凭据的用途分配留空，由界面在发现/选择模型后补。
# * verify_state 照抄旧结论但不伪造指纹（verify_fingerprint 留空）：
#   旧结论属于旧配置，applies_to_current_config 会如实为 false，不会被当成「已验证这个模型」。
# * 自定义标签原样保留为 custom:<tag>（不产生任何新执行能力，见 usages.py 说明）。
_MODEL_CATALOG_BACKFILL: list[str] = [
    """
    INSERT OR IGNORE INTO credential_models (
        id, credential_id, model_id, display_name, source, capabilities,
        verify_state, verified_at, verify_error, verify_fingerprint,
        context_window, discovered_at, updated_at
    )
    SELECT
        'cm_legacy_' || c.id,
        c.id,
        trim(c.default_model),
        NULL,
        'legacy',
        '[]',
        CASE
            WHEN c.verify_state IN ('verified', 'legacy') THEN c.verify_state
            WHEN c.verify_state = 'failed' THEN 'failed'
            ELSE 'unverified'
        END,
        c.verified_at,
        c.verify_error,
        NULL,
        NULL,
        c.updated_at,
        c.updated_at
    FROM credentials c
    WHERE c.default_model IS NOT NULL AND trim(c.default_model) <> ''
    """,
    """
    INSERT OR IGNORE INTO model_usages (id, usage_key, credential_id, model_id, mode, updated_at)
    SELECT
        'mu_legacy_' || c.id || '_' || m.usage_key,
        m.usage_key,
        c.id,
        trim(c.default_model),
        -- 历史标签回填是「兼容映射」，不是用户显式指定：基线里 tags 只参与选择政策，
        -- 从不锁定某把 Key；写成 explicit 会让老用户那把它已停用/欠费的 Key 把
        -- 主对话直接打成硬失败（违反「保留既有凭据选择政策」）。
        -- 运行时只把 mode='explicit' 当显式指定，legacy 行只保留可见性与映射。
        'legacy',
        c.updated_at
    FROM credentials c
    CROSS JOIN json_each(c.tags) AS t
    JOIN (
        SELECT 'main-loop' AS tag, 'main-chat' AS usage_key
        UNION ALL SELECT 'main-loop', 'general-chat'
        UNION ALL SELECT 'subagent', 'subagent'
        UNION ALL SELECT 'vision', 'vision'
        UNION ALL SELECT 'video', 'video'
        UNION ALL SELECT 'audio', 'audio'
        UNION ALL SELECT 'research', 'research'
        UNION ALL SELECT 'embedding', 'embedding'
    ) AS m ON m.tag = t.value
    WHERE c.default_model IS NOT NULL AND trim(c.default_model) <> ''
    """,
    """
    INSERT OR IGNORE INTO model_usages (id, usage_key, credential_id, model_id, mode, updated_at)
    SELECT
        'mu_legacy_' || c.id || '_custom_' || t.value,
        'custom:' || t.value,
        c.id,
        trim(c.default_model),
        -- 同上：历史自定义标签是兼容映射，不是显式指定（不产生执行能力）。
        'legacy',
        c.updated_at
    FROM credentials c
    CROSS JOIN json_each(c.tags) AS t
    WHERE t.value NOT IN (
            'main-loop', 'subagent', 'vision', 'video', 'audio', 'research', 'embedding'
        )
        AND trim(t.value) <> ''
        AND c.default_model IS NOT NULL AND trim(c.default_model) <> ''
    """,
    """
    INSERT OR IGNORE INTO settings (key, value, updated_at)
    SELECT
        'model.default',
        json_object('credential_id', c.id, 'model_id', trim(c.default_model)),
        c.updated_at
    FROM credentials c
    WHERE c.is_default = 1
        AND c.default_model IS NOT NULL AND trim(c.default_model) <> ''
    ORDER BY c.created_at, c.id
    LIMIT 1
    """,
]

# 只追加迁移 73：新表 + 索引 + 一次性回填。
MIGRATIONS.append((73, list(_MODEL_CATALOG_DDL) + list(_MODEL_CATALOG_BACKFILL)))

# 补偿入口（新，74）：补偿 72 的全部语句 + 迁移 73 的**建对象语句**。
# 按既有契约，补偿只重放 DDL（不重放回填：数据迁移只跑一次；对象被删后补建对象即可）。
MIGRATIONS.append(
    (
        74,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 72 for stmt in stmts]
            + list(_MODEL_CATALOG_DDL)
        ),
    )
)

# ── 对话页 §一（2026-11-09）：工具失败进入任务栏的结构化事实 ───────────────────
# 用户口径：单次工具失败默认只保留在执行记录里；任务栏只展示值得持续关注的工作、
# 需要处理的阻碍与待核查的结果。判定必须用程序字段（code / category / recoverable /
# result_status），不按错误文本关键词猜，也不为每次错误额外调用模型。
#
# status 列仍是既有三态（success / failed / cancelled），不改历史行语义；
# result_status 存 ToolResult.status 的协议事实（例如 awaiting_approval：
# ok=True 但仍在等待用户确认），供过程区区分「调用成功」与「等待审批」。
# 旧行这几列为 NULL —— 读侧按「没有结构化事实」处理（默认不进任务栏），
# 不回溯猜测、不改写历史。
_TOOL_RECORD_FACT_DDL: list[str] = [
    "ALTER TABLE tool_records ADD COLUMN code TEXT",
    "ALTER TABLE tool_records ADD COLUMN category TEXT",
    "ALTER TABLE tool_records ADD COLUMN recoverable INTEGER",
    "ALTER TABLE tool_records ADD COLUMN result_status TEXT",
]

#: 工具历史表本体（迁移 20 的同一形状）：只进补偿入口，不进迁移 75。
#: 补偿要求「清单里的列所在表丢得掉、补得回来」—— 没有 CREATE TABLE 时
#: ADD COLUMN 无处可加；放在 75 里会让每次升级都多一条 IF NOT EXISTS 的无用语句。
_TOOL_RECORD_BASE_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS tool_records (
        id             TEXT PRIMARY KEY,
        turn_id        TEXT NOT NULL,
        topic_id       TEXT,
        call_id        TEXT NOT NULL DEFAULT '',
        seq            INTEGER NOT NULL DEFAULT 0,
        tool_name      TEXT NOT NULL,
        arguments      TEXT NOT NULL DEFAULT '{}',
        output         TEXT NOT NULL DEFAULT '',
        status         TEXT NOT NULL DEFAULT 'success',
        error          TEXT NOT NULL DEFAULT '',
        duration_ms    INTEGER,
        truncated      INTEGER NOT NULL DEFAULT 0,
        output_missing INTEGER NOT NULL DEFAULT 0,
        missing_reason TEXT NOT NULL DEFAULT '',
        created_at     TEXT NOT NULL
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_tool_records_turn ON tool_records(turn_id)",
    "CREATE INDEX IF NOT EXISTS idx_tool_records_created ON tool_records(created_at)",
    """
    CREATE UNIQUE INDEX IF NOT EXISTS idx_tool_records_call
        ON tool_records(turn_id, call_id) WHERE call_id <> ''
    """,
]

# 只追加迁移 75：给工具历史补结构化事实列。
MIGRATIONS.append((75, list(_TOOL_RECORD_FACT_DDL)))

# 补偿入口（新，76）：补偿 74 的全部语句 + 工具历史表本体 + 迁移 75 的追加列。
# 与 66/68/70/72/74 同口径：纯追加 DDL；「版本已登记但列/表丢失」的存量库
# 由 migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        76,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 74 for stmt in stmts]
            + list(_TOOL_RECORD_BASE_DDL)
            + list(_TOOL_RECORD_FACT_DDL)
        ),
    )
)

# ── P1R-C（2026-11-10）：P1-04 单调导航版本（申请绑定真实导航位置）──────────
# 只追加迁移 77 + 补偿 78；历史迁移一条不动。表语义见
# services/navigation_version.py 与 storage/migration_p1r_navigation.py。
from agent.storage.migration_p1r_navigation import MIGRATION as _P1R_NAVIGATION_MIGRATION  # noqa: E402

MIGRATIONS.append(_P1R_NAVIGATION_MIGRATION)

# 补偿入口（新，78）：补偿 76 的全部语句 + 导航版本表建表 DDL。
# 与 66/68/70/72/74/76 同口径：纯追加 DDL；「版本已登记但表丢失」的存量库由
# migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        78,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 76 for stmt in stmts]
            + [
                stmt
                for stmt in _P1R_NAVIGATION_MIGRATION[1]
                if " ".join(str(stmt).split())[:6].upper().startswith(("CREATE", "ALTER"))
            ]
        ),
    )
)

# ── R14-B（2026-11-10 第三轮）：恢复记录持久化 + 唯一答案身份 + 迟到答案（F03/F04/F13）──
# 只追加迁移 79 + 补偿 80；历史迁移一条不动。表/列语义见
# storage/migration_r14_b_recovery.py 与 services/topic_recovery.py。
from agent.storage.migration_r14_b_recovery import (  # noqa: E402
    COMPENSATION_DDL as _R14_B_COMPENSATION_DDL,
)
from agent.storage.migration_r14_b_recovery import MIGRATION as _R14_B_RECOVERY_MIGRATION  # noqa: E402

MIGRATIONS.append(_R14_B_RECOVERY_MIGRATION)

# 补偿入口（新，80）：补偿 78 的全部语句 + 迁移 79 的建对象语句。
# 与 66/68/70/72/74/76/78 同口径：纯追加 DDL（CREATE TABLE/INDEX IF NOT EXISTS +
# ADD COLUMN）；「版本已登记但对象缺失」的存量库由 migrate.verify_required_objects
# 重放这里补齐（REQUIRED_OBJECTS 的 7 项由 Lead 在迁移落地后加入），不改任何数据行。
MIGRATIONS.append(
    (
        80,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 78 for stmt in stmts]
            + list(_R14_B_COMPENSATION_DDL)
        ),
    )
)

# ── R15-D / R4（2026-11-11 第四轮）：逻辑答案执行权 + 租约心跳（契约 §6）──
# 只追加迁移 81 + 补偿 82；历史迁移一条不动。表语义见
# services/topic_recovery.py 与 storage/migration_r15_r4_recovery_lease.py。
from agent.storage.migration_r15_r4_recovery_lease import (  # noqa: E402
    COMPENSATION_DDL as _R15_R4_COMPENSATION_DDL,
)
from agent.storage.migration_r15_r4_recovery_lease import (  # noqa: E402
    MIGRATION as _R15_R4_RECOVERY_LEASE_MIGRATION,
)

MIGRATIONS.append(_R15_R4_RECOVERY_LEASE_MIGRATION)

# 补偿入口（新，82）：补偿 80 的全部语句 + 迁移 81 的建对象语句。
# 与既有补偿同口径：纯追加 DDL（CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN）；
# 「版本已登记但对象缺失」的存量库由 migrate.verify_required_objects 重放这里补齐，
# 不改任何数据行。
MIGRATIONS.append(
    (
        82,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 80 for stmt in stmts]
            + list(_R15_R4_COMPENSATION_DDL)
        ),
    )
)

# ── R16-A（2026-11-11 第五轮）：完整位置状态 + 导航命令身份 + 逻辑答案暂存 ──
# 只追加迁移 83 + 补偿 84；历史迁移一条不动。表/列语义见
# storage/migration_r16_position_state.py 与 services/position_state.py。
# 补偿 84 = 补偿 82 的全部语句 + 迁移 83 的建对象语句（CREATE / ALTER）；
# 种子行与 phase 回填只在迁移 83 里执行一次（migrate 的补偿口径只建对象、不改数据）。
from agent.storage.migration_r16_position_state import (  # noqa: E402
    COMPENSATION_DDL as _R16_A_COMPENSATION_DDL,
)
from agent.storage.migration_r16_position_state import MIGRATION as _R16_A_POSITION_MIGRATION  # noqa: E402

MIGRATIONS.append(_R16_A_POSITION_MIGRATION)

# 补偿入口（新，84）：补偿 82 的全部语句 + 迁移 83 的建对象语句。
# 与 66/68/70/72/74/76/78/80/82 同口径：纯追加 DDL（CREATE TABLE/INDEX IF NOT EXISTS +
# ADD COLUMN）；「版本已登记但对象缺失」的存量库由 migrate.verify_required_objects
# 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        84,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 82 for stmt in stmts]
            + list(_R16_A_COMPENSATION_DDL)
        ),
    )
)

# ── R29（2026-12-07）：话题—板绑定 + 卡片归档/消息引用（迁移 85/86/87/88）──
# 只追加；历史迁移一条不动。语义见 docs/multi-board-20261207-contract.md §2.1/§3.1。
from agent.storage.migration_r29_topic_boards import (  # noqa: E402
    COMPENSATION_DDL as _R29_A_COMPENSATION_DDL,
)
from agent.storage.migration_r29_topic_boards import MIGRATION as _R29_A_TOPIC_BOARDS  # noqa: E402

MIGRATIONS.append(_R29_A_TOPIC_BOARDS)

# 补偿入口（新，86）：补偿 84 的全部语句 + 迁移 85 的建对象语句。
MIGRATIONS.append(
    (
        86,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 84 for stmt in stmts]
            + list(_R29_A_COMPENSATION_DDL)
        ),
    )
)

from agent.storage.migration_r29_card_refs import (  # noqa: E402
    COMPENSATION_DDL as _R29_B_COMPENSATION_DDL,
)
from agent.storage.migration_r29_card_refs import MIGRATION as _R29_B_CARD_REFS  # noqa: E402

MIGRATIONS.append(_R29_B_CARD_REFS)

# 补偿入口（新，88）：补偿 86 的全部语句 + 迁移 87 的建对象语句。
MIGRATIONS.append(
    (
        88,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 86 for stmt in stmts]
            + list(_R29_B_COMPENSATION_DDL)
        ),
    )
)

# ── 统一提问（2026-12-12）：问题组持久化 + 提交交付方式（迁移 89/90）──────────
# 契约见 docs/ask-user-contract-20261212.md §3；读写唯一入口是 agent/questions/service.py。
#
# 为什么单独一张表：待答门禁是**实例级全局**状态，必须能跨重启、跨重连、跨页面读取；
# 只放在内存里，刷新或重启后「有一组问题在等回答」这件事就没了，门禁会静默失效。
#
# board_submissions 的**交付方式**列。契约原文写的是 delivery，但 board_submissions
# 从迁移 35 起就有一个 delivery 列，存的是「这次提交交付了什么」的 JSON 载荷
# （submission._record_submission 用 models.dumps(delivery) 写入、interactive_store
# 读出当 JSON 用）。同名重用会被 _apply_statements 的「列已存在就跳过」静默吞掉，
# 强行写还会把历史提交的 JSON 覆盖成 'plan' —— 所以新列叫 delivery_kind：
#   plan=板面提交的规划交付（历史行默认值）｜chat=板上普通聊天｜execute=已确认意图执行。
# 该偏差已报主智能体裁决（2026-12-12）。
_QUESTION_GROUP_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS question_groups (
        id                      TEXT PRIMARY KEY,
        instance_id             TEXT NOT NULL,
        turn_id                 TEXT NOT NULL,
        topic_id                TEXT NOT NULL DEFAULT '',
        mode                    TEXT NOT NULL CHECK (mode IN ('normal','interactive')),
        delivery                TEXT NOT NULL CHECK (delivery IN ('chat','plan')),
        board_id                TEXT NOT NULL DEFAULT '',
        submission_id           TEXT NOT NULL DEFAULT '',
        origin_message          TEXT NOT NULL DEFAULT '',
        intro                   TEXT NOT NULL DEFAULT '',
        questions               TEXT NOT NULL DEFAULT '[]',
        answers                 TEXT NOT NULL DEFAULT '[]',
        state                   TEXT NOT NULL DEFAULT 'waiting'
                                CHECK (state IN ('waiting','answered','declined')),
        answer_request_id       TEXT NOT NULL DEFAULT '',
        decline_request_id      TEXT NOT NULL DEFAULT '',
        continuation_turn_id    TEXT NOT NULL DEFAULT '',
        continuation_state      TEXT NOT NULL DEFAULT 'none',
        continuation_error      TEXT NOT NULL DEFAULT '',
        continuation_claimed_at TEXT NOT NULL DEFAULT '',
        created_at              TEXT NOT NULL,
        updated_at              TEXT NOT NULL,
        answered_at             TEXT NOT NULL DEFAULT '',
        declined_at             TEXT NOT NULL DEFAULT ''
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_question_groups_state ON question_groups(state, created_at)",
    "CREATE INDEX IF NOT EXISTS idx_question_groups_turn ON question_groups(turn_id)",
    "CREATE INDEX IF NOT EXISTS idx_question_groups_instance ON question_groups(instance_id, state)",
    "ALTER TABLE board_submissions ADD COLUMN delivery_kind TEXT NOT NULL DEFAULT 'plan'",
]

# 只追加迁移 89：新表 + 3 个索引 + board_submissions.delivery 列。
MIGRATIONS.append((89, list(_QUESTION_GROUP_DDL)))

# 补偿入口（新，90）：补偿 88 的全部语句 + 迁移 89 的建对象语句。
# 与 66/68/70/72/74/76/78/80/82/84/86/88 同口径：纯追加 DDL
# （CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN）；「版本已登记但对象缺失」的存量库
# 由 migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        90,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 88 for stmt in stmts]
            + list(_QUESTION_GROUP_DDL)
        ),
    )
)


# ── 话题指纹批量读取（2026-12-14）：memory_index(fragment_id) 索引（迁移 91/92）──────
# 为什么需要：单话题指纹按 fragment_id 取一个片段的索引行，批量接口也要按
# fragment_id LEFT JOIN memory_index。现库只有 idx_memory_index_topic（topic_id
# 前导），对 fragment_id 的查找只能全表扫描（迁移前实测 EXPLAIN QUERY PLAN 为
# "SCAN memory_index"，见 _qio038-phase1/evidence/backend/migration-index-before.json）。
# 只追加、只建对象，不动任何数据行；索引是幂等的 IF NOT EXISTS。
_MEMORY_INDEX_FRAGMENT_DDL: list[str] = [
    "CREATE INDEX IF NOT EXISTS idx_memory_index_fragment ON memory_index(fragment_id)",
]

MIGRATIONS.append((91, list(_MEMORY_INDEX_FRAGMENT_DDL)))

# 补偿入口（新，92）：补偿 90 的全部语句 + 迁移 91 的建对象语句。
# 与 66/68/70/72/74/76/78/80/82/84/86/88/90 同口径：纯追加 DDL
# （CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN）；「版本已登记但对象缺失」的
# 存量库由 migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        92,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 90 for stmt in stmts]
            + list(_MEMORY_INDEX_FRAGMENT_DDL)
        ),
    )
)


# ── 历史消息分页（2026-12-14）：messages(fragment_id, created_at DESC, id DESC) ────────
# 为什么需要：历史消息页从最近往前翻，一页 = 同一话题（若干片段）里按
# (created_at DESC, id DESC) 取 limit+1 条，再回表读 content/raw。现库只有
# idx_messages_fragment(fragment_id) 与 idx_messages_created(created_at)：
# * 前者只能按 fragment_id 取行，页序要靠临时 B 树重排（整段话题消息进排序器，
#   排序记录里带 content/raw 正文，话题越大越慢）；
# * 后者是全局 created_at 序，收不成「同一话题的若干片段」这一段有序范围。
# 复合索引把「片段过滤 + 页序」放进同一个索引：候选集只需 (id, created_at)，
# 可覆盖索引取得；正文/raw 只对最终一页的行回表（分页查询已改为先筛候选集）。
# 只追加、只建对象，不动任何数据行；索引是幂等的 IF NOT EXISTS。
# 索引列顺序：fragment_id 前导（过滤），随后 created_at DESC, id DESC 与
# session_messages_page 的 ORDER BY 逐列一致。
_MESSAGES_PAGE_INDEX_DDL: list[str] = [
    "CREATE INDEX IF NOT EXISTS idx_messages_fragment_created_id "
    "ON messages(fragment_id, created_at DESC, id DESC)",
]

MIGRATIONS.append((93, list(_MESSAGES_PAGE_INDEX_DDL)))

# 补偿入口（新，94）：补偿 92 的全部语句 + 迁移 93 的建对象语句。
# 与 66/68/70/72/74/76/78/80/82/84/86/88/90/92 同口径：纯追加 DDL
# （CREATE TABLE/INDEX IF NOT EXISTS + ADD COLUMN）；「版本已登记但对象缺失」的
# 存量库由 migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        94,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 92 for stmt in stmts]
            + list(_MESSAGES_PAGE_INDEX_DDL)
        ),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
# 统一提问 + 指纹索引 + 消息分页索引 + Phase 3C 分段暂存表：补偿版本 = max(MIGRATIONS 版本)。
COMPENSATION_VERSION = MIGRATIONS[-1][0]

# ── Phase 3C（2026-12-27）：分段回答的轻量暂存元数据（迁移 95/96）────────────────
# 只追加、只建对象，不改任何历史迁移 / 不动 messages 行：正式回答仍是 messages 一行
# （content = join_answer_segments，answer_key 部分唯一索引不变）。本表只是「已交付
# 段落的可恢复快照」：每个逻辑答案（answer_key 主键）一行，LOOP 节流写入（调用方保证
# >= 1.2s 且仅内容变化时），进程崩溃最多丢最后约 1.2s 的流式文字；未命中本表的旧消息
# 按单段兼容读取（services.answer_segments.read_answer_segments）。
# 列语义：
#   answer_key      逻辑答案身份（save_normal_answer 同一 answer_key_for 口径）。
#   turn_id / user_message_id / topic_id / fragment_id  归属事实（续作不复制旧历史）。
#   answer_id       ans_<short>[_e<epoch>] 逻辑回答身份；delivery_epoch 从 1 起。
#   parent_answer_id / from_topic_id  已批准话题切换后的关联续作：父答案 + 旧话题。
#   status          streaming / sealed / complete / stopped / interrupted / failed。
#   sequence        本行最近一次写入的序号（乐观并发：旧写入不覆盖新状态）。
#   content         该逻辑答案当前全部已交付段落的合并正文（派生缓存，非权威最终消息）。
#   segments_json   紧凑段落元数据 [{segment_id, sequence, topic_id, content, status,
#                   delivery_epoch, created_at, tool_call_ids, ...}]（不含媒体 / 历史）。
#   first_staged_at / staged_at / updated_at  首次写入 / 最近写入 / 最终收口时间。
#   completed_at    正式 save_normal_answer 成功收口的时间（同事务清空正文暂存）。
_ANSWER_SEGMENTS_DDL: list[str] = [
    """
    CREATE TABLE IF NOT EXISTS answer_segments (
        answer_key           TEXT PRIMARY KEY,
        turn_id              TEXT NOT NULL DEFAULT '',
        user_message_id      TEXT,
        topic_id             TEXT NOT NULL DEFAULT '',
        fragment_id          TEXT,
        answer_id            TEXT NOT NULL DEFAULT '',
        delivery_epoch       INTEGER NOT NULL DEFAULT 1,
        parent_answer_id     TEXT NOT NULL DEFAULT '',
        from_topic_id        TEXT NOT NULL DEFAULT '',
        status               TEXT NOT NULL DEFAULT 'streaming',
        sequence             INTEGER NOT NULL DEFAULT 0,
        content              TEXT NOT NULL DEFAULT '',
        segments_json        TEXT NOT NULL DEFAULT '[]',
        first_staged_at      TEXT NOT NULL DEFAULT '',
        staged_at            TEXT NOT NULL DEFAULT '',
        updated_at           TEXT NOT NULL DEFAULT '',
        completed_at         TEXT,
        completed_message_id TEXT,
        CHECK (length(answer_key) > 0)
    )
    """,
    "CREATE INDEX IF NOT EXISTS idx_answer_segments_turn ON answer_segments(turn_id)",
    "CREATE INDEX IF NOT EXISTS idx_answer_segments_answer ON answer_segments(answer_id)",
]

MIGRATIONS.append((95, list(_ANSWER_SEGMENTS_DDL)))

# 补偿入口（新，96）：补偿 94 的全部语句 + 迁移 95 的建对象语句。纯追加 DDL
# （CREATE TABLE/INDEX IF NOT EXISTS）；「版本已登记但对象缺失」的存量库由
# migrate.verify_required_objects 重放这里补齐，不改任何数据行。
MIGRATIONS.append(
    (
        96,
        _dedupe_statements(
            [stmt for target, stmts in MIGRATIONS if target == 94 for stmt in stmts]
            + list(_ANSWER_SEGMENTS_DDL)
        ),
    )
)

SCHEMA_VERSION = MIGRATIONS[-1][0]
# Phase 3C 分段回答暂存表：补偿版本 = max(MIGRATIONS 版本) = 96。
COMPENSATION_VERSION = MIGRATIONS[-1][0]
