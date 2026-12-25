/* Markdown das respostas. O texto vem de um modelo, então é tratado como não
 * confiável: HTML aparece escrito, imagem remota não é carregada (abrir a
 * conversa avisaria o servidor dela) e só http, https e mailto viram link. */

import MarkdownIt from "./vendor/markdown-it.js";

const md = new MarkdownIt({ html: false, breaks: true, linkify: true }).disable("image");
md.linkify.set({ fuzzyLink: false, fuzzyEmail: false });
md.validateLink = (url) => /^(https?:|mailto:)/i.test(url.trim());

const { rules } = md.renderer;
rules.link_open = (tokens, i, options, _env, self) => {
  tokens[i].attrSet("target", "_blank");
  tokens[i].attrSet("rel", "noopener noreferrer");
  return self.renderToken(tokens, i, options);
};
/* A página já tem h1 e h2; os títulos da resposta entram abaixo deles. */
rules.heading_open = rules.heading_close = (tokens, i, options, _env, self) => {
  tokens[i].tag = `h${Math.min(6, Number(tokens[i].tag[1]) + 2)}`;
  return self.renderToken(tokens, i, options);
};
/* Código e tabela rolam sozinhos; `tabindex` leva o teclado até eles. */
const code = (tokens, i) =>
  `<pre class="k-md__codigo" tabindex="0"><code>${md.utils.escapeHtml(tokens[i].content)}</code></pre>`;
rules.fence = code;
rules.code_block = code;
rules.table_open = () => '<div class="k-md__tabela" tabindex="0" role="region" aria-label="Tabela"><table>';
rules.table_close = () => "</table></div>";

export const markdown = (text) => md.render(String(text ?? ""));
