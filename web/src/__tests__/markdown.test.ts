// @vitest-environment jsdom
import { describe, expect, it } from "vitest";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { markdown } from "../../../kairos_web/ui/js/markdown.js";
// @ts-expect-error The shipped SPA uses native JavaScript modules.
import { initialTurnState, turnMarkup } from "../../../kairos_web/ui/js/views/chat.js";

const render = (text: string) => {
  const root = document.createElement("div");
  root.innerHTML = markdown(text);
  return root;
};

describe("Markdown das respostas", () => {
  it("formata títulos, listas, tabelas e código abaixo dos títulos da página", () => {
    const root = render("# Título\n\n- um\n- dois\n\n| a | b |\n| - | - |\n| 1 | 2 |\n\n```js\nif (a < b) {}\n```");
    expect(root.querySelector("h1, h2")).toBeNull();
    expect(root.querySelector("h3")!.textContent).toBe("Título");
    expect(root.querySelectorAll("li")).toHaveLength(2);
    expect(root.querySelectorAll("td")).toHaveLength(2);
    expect(root.querySelector("pre")!.textContent).toBe("if (a < b) {}\n");
  });

  it("mantém as quebras de linha simples", () => {
    expect(render("um\ndois").querySelectorAll("br")).toHaveLength(1);
  });

  it.each([
    "<img src=x onerror=alert(1)>",
    "<script>alert(1)</script>",
    "```\n</code></pre><img src=x onerror=alert(1)>\n```",
    "```\"><img src=x onerror=alert(1)>\ncódigo\n```",
    "`<img src=x>`",
    "![x](https://exemplo.test/pixel.png?dados=segredo)",
    "![x][y]\n\n[y]: https://exemplo.test/pixel.png",
    "[x](https://exemplo.test \"\\\" onmouseover=alert(1) x=\")",
  ])("não cria elemento ativo nem carrega recurso: %s", (text) => {
    const root = render(text);
    expect(root.querySelector("img, script, iframe, link, style, form")).toBeNull();
    expect([...root.querySelectorAll("*")].flatMap((el) => el.getAttributeNames())
      .filter((name) => name.startsWith("on") || name === "src" || name === "style")).toEqual([]);
  });

  it.each(["javascript:alert(1)", "JaVaScRiPt:alert(1)", "java&#115;cript:alert(1)", "data:text/html,x",
    "vbscript:x", "file:///etc/passwd", "/api/config", "//exemplo.test"])("não cria link para %s", (url) => {
    expect(render(`[clique](${url}) <${url}>`).querySelector("a")).toBeNull();
  });

  it("abre links externos sem entregar a origem do painel", () => {
    const link = render("[docs](https://exemplo.test/a)").querySelector("a")!;
    expect([link.href, link.target, link.rel]).toEqual(["https://exemplo.test/a", "_blank", "noopener noreferrer"]);
  });

  it("aceita uma resposta ainda incompleta durante a transmissão", () => {
    const root = document.createElement("div");
    root.innerHTML = turnMarkup({ ...initialTurnState(), status: "streaming", text: "Veja:\n\n```py\nprint(" });
    expect(root.querySelector("pre")!.textContent).toContain("print(");
    expect(root.querySelector("[data-active-turn]")).not.toBeNull();
  });
});
