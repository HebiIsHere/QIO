/**
 * Markdown 解析管线（唯一实例）。
 *
 * 为什么单独放在这里：对话正文、结果卡的阅读态与结果卡的原位编辑必须用**同一条**
 * remark / GFM 管线。三处各建一个 processor 看似一样，实际会在插件顺序、
 * 选项和版本上慢慢分叉；这里只建一次，任何入口都从这里取解析树。
 *
 * 为什么**没有** remark-directive（QIO 0.38 实测问题 #1）：
 * directive 语法把普通文本里的冒号当成指令——`15:00` 被解析成
 * textDirective{name:"00"}（子节点为空），`08:30`、`1:2` 同理；渲染层只画
 * 子节点，于是字面量 `:00` 被吃掉，`15:00` 显示成 `15`（聊天正文、成果卡阅读态、
 * 成果卡原位编辑三处同时出错）。全仓库确认过：没有任何一处真正依赖 directive
 * 语法（没有可渲染的指令、没有内联组件），它只带来了这个误解析。
 * 因此它不进唯一管线——**不支持的东西就不该出现在解析结果里**。
 *
 * 若将来真要支持 directive：不能只把插件加回来。必须先在
 * MarkdownContent.vue / replyMarkdown.ts 里按 `node.position.start/end.offset`
 * 从**源文本**取回原始字面量（不受支持的节点按源码原样保留），否则同一类
 * 「冒号文本被吞」的问题会立刻回来。
 *
 * processor 自身无状态，可以安全复用（流式期间同一帧可能解析多次）。
 */
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";

export const markdownProcessor = unified().use(remarkParse).use(remarkGfm);

/** Markdown 源码 → mdast 语法树（已经跑过全部 transformer）。 */
export function parseMarkdownTree(source: string): any {
  const tree = markdownProcessor.parse(String(source ?? ""));
  markdownProcessor.runSync(tree);
  return tree;
}
