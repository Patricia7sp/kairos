// @vitest-environment jsdom
import { afterEach, expect, it, vi } from "vitest";
// @ts-expect-error A SPA servida é JavaScript sem etapa de build.
import { assistantView } from "../../../kairos_web/ui/js/views/assistant.js";
// @ts-expect-error A SPA servida é JavaScript sem etapa de build.
import { api } from "../../../kairos_web/ui/js/api.js";

const unavailable = { status: "unavailable", reason: "source_not_integrated", items: [] };
const overview = (session: string) => ({
  period: { from: "2026-12-10T00:00:00Z", until: "2026-12-11T00:00:00Z", time_zone: "UTC" },
  generated_at: "2026-12-10T12:00:00Z",
  sources: {
    audit: unavailable, cron: unavailable,
    runtime: { status: "available", counts: { running: 1 }, items: [{
      session_id: session, href: `/api/assistant/projects/test/sessions/${session}`, state: "running", runtime: "codex", cost: { status: "unknown" },
    }] },
  },
});

afterEach(() => vi.restoreAllMocks());

it("mostra trabalho real, fontes pendentes e reconsulta ao voltar à rede", async () => {
  vi.spyOn(api, "assistantProjects").mockResolvedValue({ projects: [{ id: "one", name: "Projeto" }] });
  const load = vi.spyOn(api, "assistantOverview").mockResolvedValue(overview("sessão ligada"));
  const root = document.createElement("main");
  const dispose = await assistantView(root);
  try {
    expect(root.textContent).toContain("sessão ligada");
    expect(root.textContent).toContain("Fonte ainda não integrada");
    expect(root.textContent).toContain("Custo desconhecido");
    load.mockResolvedValue(overview("sessão atualizada"));
    window.dispatchEvent(new Event("online"));
    await vi.waitFor(() => expect(root.textContent).toContain("sessão atualizada"));
  } finally { dispose(); }
});

it("descarta resposta de projeto anterior, mesmo se ela chegar depois", async () => {
  vi.spyOn(api, "assistantProjects").mockResolvedValue({ projects: [{ id: "one", name: "Primeiro" }, { id: "two", name: "Segundo" }] });
  let release: (value: ReturnType<typeof overview>) => void = () => {};
  const first = new Promise<ReturnType<typeof overview>>((resolve) => { release = resolve; });
  vi.spyOn(api, "assistantOverview").mockResolvedValueOnce(overview("inicial")).mockReturnValueOnce(first).mockResolvedValueOnce(overview("segundo projeto"));
  const root = document.createElement("main");
  const dispose = await assistantView(root);
  try {
    window.dispatchEvent(new Event("online"));
    const select = root.querySelector("select")!;
    select.value = "two";
    select.dispatchEvent(new Event("change"));
    await vi.waitFor(() => expect(root.textContent).toContain("segundo projeto"));
    release(overview("atrasada"));
    await Promise.resolve();
    expect(root.textContent).toContain("segundo projeto");
    expect(root.textContent).not.toContain("atrasada");
  } finally { dispose(); }
});

it("restaura o resumo após uma falha e sinaliza despacho delegado indisponível", async () => {
  vi.spyOn(api, "assistantProjects").mockResolvedValue({ projects: [{ id: "one", name: "Projeto" }] });
  const response = overview("tarefa filha");
  const item = response.sources.runtime.items[0];
  vi.spyOn(api, "assistantOverview").mockRejectedValueOnce(new Error("offline")).mockResolvedValue({
    ...response,
    sources: { ...response.sources, runtime: { ...response.sources.runtime, items: [{
      ...item, task: { id: "child", parent_id: "nearly-parent", dispatch_unavailable: true },
    }] } },
  });
  const root = document.createElement("main");
  const dispose = await assistantView(root);
  try {
    expect(root.textContent).toContain("Resumo indisponível");
    window.dispatchEvent(new Event("online"));
    await vi.waitFor(() => expect(root.textContent).toContain("tarefa filha"));
    expect(root.textContent).toContain("Execução delegada indisponível");
    expect(root.textContent).toContain("Filha da tarefa nearly-p");
  } finally { dispose(); }
});
