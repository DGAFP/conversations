const ONLY_BR_TAGS_PATTERN = /^(?:<br\s*\/?>)(?:\s*<br\s*\/?>)*$/i;
const GLOBAL_BR_TAG_PATTERN = /<br\s*\/?>/gi;

interface MdastNode {
  type: string;
  value?: string;
  children?: MdastNode[];
}

const replaceHtmlBreaks = (node: MdastNode): void => {
  if (!Array.isArray(node.children)) {
    return;
  }

  for (let index = 0; index < node.children.length; index += 1) {
    const child = node.children[index];
    if (child.type === 'html' && typeof child.value === 'string') {
      const trimmed = child.value.trim();
      if (ONLY_BR_TAGS_PATTERN.test(trimmed)) {
        const count = trimmed.match(GLOBAL_BR_TAG_PATTERN)?.length ?? 0;
        const breaks: MdastNode[] = Array.from({ length: count }, () => ({
          type: 'break',
        }));
        node.children.splice(index, 1, ...breaks);
        index += count - 1;
        continue;
      }
    }
    replaceHtmlBreaks(child);
  }
};

/**
 * Remark plugin that safely converts bare HTML `<br>`, `<br/>`, `<br />` tags
 * into mdast `break` nodes without enabling `rehype-raw`.
 *
 * Inline code, fenced/indented code blocks, math nodes, escaped tags
 * (`\<br>`, `&lt;br&gt;`), and all other HTML tags (including `<br>` with
 * attributes) remain untouched.
 */
export const remarkHtmlBreaks = () => (tree: MdastNode) => {
  replaceHtmlBreaks(tree);
};
