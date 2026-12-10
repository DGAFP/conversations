/* eslint-disable testing-library/no-container, testing-library/no-node-access, testing-library/no-unnecessary-act, @typescript-eslint/require-await */
import { CunninghamProvider } from '@gouvfr-lasuite/cunningham-react';
import { act, render, waitFor } from '@testing-library/react';
import { Suspense } from 'react';

import { ToastProvider } from '@/components/ToastProvider';

import { CompletedMarkdownBlock } from '../MessageBlock';

// Skip Shiki WASM initialization in jsdom while keeping the real react-markdown,
// remark-gfm, remark-math, remarkHtmlBreaks, and rehype-katex pipeline unmocked.
vi.mock('../../utils/shiki', () => ({
  getHighlighter: () => Promise.resolve(null),
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}));

const renderMarkdown = async (content: string) => {
  let result!: ReturnType<typeof render>;
  await act(async () => {
    result = render(
      <CunninghamProvider>
        <ToastProvider>
          <Suspense fallback={null}>
            <CompletedMarkdownBlock content={content} />
          </Suspense>
        </ToastProvider>
      </CunninghamProvider>,
    );
  });
  return result;
};

describe('CompletedMarkdownBlock real Markdown pipeline (<br> & XSS)', () => {
  it('renders <br>, <br/>, <br />, <BR>, and consecutive <br><br> inside GFM table cells', async () => {
    const markdown = [
      '| Status | Details | Code example |',
      '| --- | --- | --- |',
      '| Permanent | Line 1<br>Line 2<br/>Line 3<br />Line 4<BR>Line 5 | `<br>` |',
      '| Contract | **Bold<br>next**<br><br>Paragraph 2 | `<br />` |',
    ].join('\n');

    const { container } = await renderMarkdown(markdown);

    await waitFor(() => {
      expect(container.querySelector('table')).toBeInTheDocument();
    });

    const rows = container.querySelectorAll('tbody tr');
    expect(rows).toHaveLength(2);

    const firstRowCells = rows[0].querySelectorAll('td');
    expect(firstRowCells[1].querySelectorAll('br')).toHaveLength(4);
    expect(firstRowCells[1].textContent).not.toContain('<br');
    expect(firstRowCells[1].textContent).not.toContain('<BR');

    // Inline code in the third cell stays literal
    expect(firstRowCells[2].querySelectorAll('br')).toHaveLength(0);
    expect(firstRowCells[2].querySelector('code')?.textContent).toBe('<br>');

    const secondRowCells = rows[1].querySelectorAll('td');
    expect(secondRowCells[1].querySelector('strong br')).toBeInTheDocument();
    expect(secondRowCells[1].querySelectorAll('br')).toHaveLength(3);
    expect(secondRowCells[1].textContent).not.toContain('<br');

    expect(secondRowCells[2].querySelectorAll('br')).toHaveLength(0);
    expect(secondRowCells[2].querySelector('code')?.textContent).toBe('<br />');
  });

  it('renders <br> variants in paragraphs, lists, blockquotes, and standalone blocks', async () => {
    const markdown = [
      'Line A<br>Line B<br/>Line C<br />Line D<BR>Line E',
      '',
      '- Item 1<br>Continuation 1',
      '- Item 2<br><br>Continuation 2',
      '',
      '> Quote 1<br />Quote 2',
      '',
      '<br>',
      '',
      '<br>\n<br>',
    ].join('\n');

    const { container } = await renderMarkdown(markdown);

    await waitFor(() => {
      expect(container.querySelector('ul')).toBeInTheDocument();
    });

    const firstParagraph = container.querySelector('p');
    expect(firstParagraph?.querySelectorAll('br')).toHaveLength(4);
    expect(firstParagraph?.textContent).not.toContain('<br');
    expect(firstParagraph?.textContent).not.toContain('<BR');

    const listItems = container.querySelectorAll('li');
    expect(listItems).toHaveLength(2);
    expect(listItems[0].querySelectorAll('br')).toHaveLength(1);
    expect(listItems[1].querySelectorAll('br')).toHaveLength(2);

    const blockquote = container.querySelector('blockquote');
    expect(blockquote?.querySelectorAll('br')).toHaveLength(1);

    // Total breaks: 4 (p) + 1 (li[0]) + 2 (li[1]) + 1 (blockquote) + 1 (<br>) + 2 (<br>\n<br>) = 11
    expect(container.querySelectorAll('br')).toHaveLength(11);
    expect(container.textContent).not.toContain('<br');
  });

  it('keeps <br> literal inside inline code, fenced code blocks, indented code blocks, and escaped text', async () => {
    const markdown = [
      'Inline `<br>` and `<br />` and escaped \\<br> and &lt;br&gt;.',
      '',
      '```html',
      '<p>Line 1<br>Line 2<br /></p>',
      '```',
      '',
      '    <br>',
    ].join('\n');

    const { container } = await renderMarkdown(markdown);

    await waitFor(() => {
      expect(container.querySelectorAll('pre')).toHaveLength(2);
    });

    expect(container.querySelectorAll('br')).toHaveLength(0);

    const codes = Array.from(container.querySelectorAll('code')).map(
      (node) => node.textContent,
    );
    expect(codes).toContain('<br>');
    expect(codes).toContain('<br />');
    expect(
      codes.some((text) => text?.includes('<p>Line 1<br>Line 2<br /></p>')),
    ).toBe(true);
    expect(codes.some((text) => text?.trim() === '<br>')).toBe(true);

    const paragraph = container.querySelector('p');
    expect(paragraph?.textContent).toContain('<br>');
  });

  it('does not interpret arbitrary raw HTML, closing </br>, or <br> with attributes (XSS protection)', async () => {
    const markdown = [
      'Safe text<br>next line',
      '',
      '<script>window.__xss = true;</script>',
      '',
      '<img src="x" onerror="window.__xss = true" />',
      '',
      '<iframe src="https://evil.example"></iframe>',
      '',
      '<a href="javascript:alert(1)">Malicious link</a>',
      '',
      '<br onclick="alert(1)">',
      '',
      '</br>',
      '',
      '<br>\n<script>alert(1)</script>',
    ].join('\n');

    const { container } = await renderMarkdown(markdown);

    await waitFor(() => {
      expect(container.querySelector('p')).toBeInTheDocument();
    });

    // Only the bare <br> in the first paragraph becomes a <br> element
    expect(container.querySelectorAll('br')).toHaveLength(1);
    expect(container.querySelector('script')).toBeNull();
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('iframe')).toBeNull();
    expect(container.querySelector('a')).toBeNull();
    expect(container.textContent).toContain('<br onclick="alert(1)">');
    expect(container.textContent).toContain('</br>');
    expect(container.textContent).toContain('<script>');
  });

  it('produces real <br> elements in innerHTML for rich-text clipboard copy', async () => {
    const { container } = await renderMarkdown(
      '| Col |\n| --- |\n| Line 1<br>Line 2 |',
    );

    await waitFor(() => {
      expect(container.querySelector('td')).toBeInTheDocument();
    });

    const cellHtml = container.querySelector('td')?.innerHTML ?? '';
    expect(cellHtml).toContain('<br>');
    expect(cellHtml).not.toContain('&lt;br&gt;');
  });
});
