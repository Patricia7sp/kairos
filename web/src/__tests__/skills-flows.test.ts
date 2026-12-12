// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { el, expectRequest, http, json } from "./view-fixture";
// @ts-expect-error Módulo JS da SPA.
import { skillsView } from "../../../kairos_web/ui/js/views/skills.js";

const inventory = {
  categorias: [{ id: "finance", total: 2 }, { id: "meu-time", total: 1 }],
  skills: [
    {
      id: "finance/valor", name: "Avaliação", description: "Desconto <img>", category: "finance",
      source: "builtin", enabled: true, version: "1.0", author: "Ana", license: "MIT",
      platforms: ["Linux", "Mac"], tags: ["ROI", "balanço", "juros", "risco"], related: ["caixa"],
    },
    { id: "caixa", name: "Fluxo", category: "finance", source: "user", enabled: false },
    { id: "relatorio", name: "Resumo", description: "ROI diário", category: "meu-time", source: "user" },
  ],
};
function mount() {
  http.mockResolvedValueOnce(json(inventory));
  return skillsView(el("main"));
}

it("combina categoria com busca por tag ou descrição e restaura a grade ao limpar", async () => {
  const ready = mount();
  expect(document.querySelector(".k-skeleton")).not.toBeNull();
  await ready;
  expectRequest(0, "GET", "/api/skills");
  expect(el('[data-cat="meu-time"]').textContent).toContain("meu time");
  expect(el('[data-skill="caixa"]').textContent).toContain("sem descrição");
  expect(document.querySelector("img")).toBeNull();
  const search = el<HTMLInputElement>("[data-busca]");
  const filter = (value: string) => {
    search.value = value;
    search.dispatchEvent(new Event("input"));
  };
  filter(" roi ");
  expect(el("[data-resumo]").textContent).toContain("2 de 3");
  el('[data-cat="finance"] span').click();
  expect(el('[aria-current="true"]').textContent).toContain("Finanças");
  expect(el("[data-resumo]").textContent).toContain("1 de 3");
  expect(el("article h3").textContent).toBe("Avaliação");
  filter("<img>");
  expect(el("article").textContent).toContain("Desconto <img>");
  filter("<script>nada</script>");
  expect(el("[data-grade]").textContent).toContain("Nada corresponde");
  expect(document.querySelector("script")).toBeNull();
  el("[data-limpar-2]").click();
  expect(search.value).toBe("");
  expect(el("[data-limpar]").hidden).toBe(true);
  expect(document.querySelectorAll("article")).toHaveLength(inventory.skills.length);
});

it("reverte ativação recusada e mantém a nova escolha depois de salvar", async () => {
  await mount();
  http.mockResolvedValueOnce(json({ error: "<img>negado" }, 403)).mockResolvedValueOnce(json({}));
  const toggle = () => el<HTMLInputElement>('[data-skill="caixa"] input');
  toggle().click();
  expect(toggle().disabled).toBe(true);
  await vi.waitFor(() => expect(toggle().disabled).toBe(false));
  expect(toggle().checked).toBe(false);
  expect(el('[role="status"]').textContent).toContain("<img>negado");
  expect(document.querySelector("img")).toBeNull();
  toggle().click();
  expectRequest(2, "PUT", "/api/skills/toggle", { name: "caixa", enabled: true });
  await vi.waitFor(() => expect(el('[role="status"]').textContent).toContain("Fluxo ativada"));
  el('[data-cat="finance"]').click();
  expect(toggle().checked).toBe(true);
  expect(el('[data-skill="caixa"] label').title).toBe("Desativar Fluxo");
});

it("distingue rota ausente de uma lista vazia", async () => {
  http.mockResolvedValueOnce(json({ error: "not_found" }, 404));
  await skillsView(el("main"));
  expect(el('[role="alert"]').textContent).toContain("rota ainda não existe");
  expect(el('[role="alert"]').textContent).toContain("/api/skills → HTTP 404");
  expect(document.querySelector("[data-busca]")).toBeNull();
});

describe("edição do SKILL.md", () => {
  // jsdom não abre diálogos nativos nem dispara o evento close.
  const proto = HTMLDialogElement.prototype;
  beforeEach(() => {
    proto.showModal = function () { this.open = true; };
    proto.close = function () { this.open = false; this.dispatchEvent(new Event("close")); };
  });
  afterEach(() => {
    Reflect.deleteProperty(proto, "showModal");
    Reflect.deleteProperty(proto, "close");
  });

  it("mantém o rascunho após falha e fecha só ao confirmar a gravação", async () => {
    await mount();
    const content = "# Valor\nA &amp; B\n</textarea><img>";
    http.mockResolvedValueOnce(json({ content }))
      .mockResolvedValueOnce(json({ error: "sem espaço" }, 503))
      .mockResolvedValueOnce(json({}));
    const card = el('[data-skill="finance/valor"]');
    expect(card.textContent).toContain("juros");
    expect(card.textContent).not.toContain("risco");
    card.querySelector<HTMLButtonElement>("[data-detalhe]")!.click();
    expect(el("dialog").textContent).toContain("risco");
    expect(el("dialog[open]").textContent).toContain("Linux, Mac");
    expect(el("dialog").textContent).toContain("Ana");
    expect(document.querySelector("dialog .k-skeleton")).not.toBeNull();
    expectRequest(1, "GET", "/api/skills/content?name=finance%2Fvalor");
    const editor = await vi.waitFor(() => el<HTMLTextAreaElement>("dialog textarea"));
    expect(editor.value).toBe(content);
    expect(document.querySelector("img")).toBeNull();
    expect(el("dialog").textContent).toContain("KAIROS_HOME/skills/finance/valor");
    editor.value = "# Revisada\n";
    const save = el<HTMLButtonElement>("[data-salvar]");
    save.click();
    expect(save.disabled).toBe(true);
    await vi.waitFor(() => expect(el('[role="status"]').textContent).toContain("sem espaço"));
    expect(el<HTMLTextAreaElement>("dialog[open] textarea").value).toBe("# Revisada\n");
    save.click();
    expectRequest(3, "PUT", "/api/skills/content", { name: "finance/valor", content: "# Revisada\n" });
    await vi.waitFor(() => expect(document.querySelector("dialog")).toBeNull());
    expect(el('[role="status"]').textContent).toContain("Avaliação salva");
  });

  it("mostra a recusa como texto em vez de habilitar edição em branco", async () => {
    await mount();
    http.mockResolvedValueOnce(json({ error: "<img>negado" }, 403));
    el('[data-skill="caixa"] [data-detalhe]').click();
    const error = await vi.waitFor(() => el('dialog [role="alert"]'));
    expect(error.textContent).toContain("<img>negado");
    expect(error.textContent).toContain("HTTP 403");
    expect(document.querySelector("dialog img, dialog textarea")).toBeNull();
  });
});
