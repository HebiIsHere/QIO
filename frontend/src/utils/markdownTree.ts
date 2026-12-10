/**
 * Markdown 解析管线（唯一实例）。
 *
 * 为什么单独放在这里：对话正文、结果卡的阅读态与结果卡的原位编辑必须用**同一条**
 * remark / GFM / directive 管线。三处各建一个 processor 看似一样，实际会在插件顺序、
 * 选项和版本上慢慢分叉；这里只建一次，任何入口都从这里取解析树。
 *
 * processor 自身无状态，可以安全复用（流式期间同一帧可能解析多次）。
 */
import { unified } from "unified";
import remarkParse from "remark-parse";
import remarkGfm from "remark-gfm";
import remarkDirective from "remark-directive";

export const markdownProcessor = unified().use(remarkParse).use(remarkGfm).use(remarkDirective);

/** Markdown 源码 → mdast 语法树（已经跑过全部 transformer）。 */
export function parseMarkdownTree(source: string): any {
  const tree = markdownProcessor.parse(String(source ?? ""));
  markdownProcessor.runSync(tree);
  return tree;
}
