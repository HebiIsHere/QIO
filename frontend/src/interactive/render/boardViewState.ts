/** Lead-owned ephemeral display state, scoped by board+card. Never persisted or sent to the server. */
export interface BoardViewStateEntry { autoDetail: boolean; detailDismissed: boolean; imageDetailOpen: boolean; readingScrollTop: number; }
export function createBoardViewStateStore(boardId: string) {
  const entries = new Map<string, BoardViewStateEntry>();
  let currentBoardId = boardId;
  function ensure(): Map<string, BoardViewStateEntry> { return entries; }
  return {
    boardId: () => currentBoardId,
    get(cardId: string): BoardViewStateEntry | undefined { return entries.get(cardId); },
    ensure(cardId: string): BoardViewStateEntry { let item=entries.get(cardId); if(!item){item={autoDetail:false,detailDismissed:false,imageDetailOpen:false,readingScrollTop:0};entries.set(cardId,item);} return item; },
    setBoard(next: string): void { if(next===currentBoardId)return; entries.clear(); currentBoardId=next; },
    forgetCard(cardId:string): void { entries.delete(cardId); },
    clear(): void { entries.clear(); },
    size(): number { return entries.size; },
  };
}
export type BoardViewStateStore = ReturnType<typeof createBoardViewStateStore>;
