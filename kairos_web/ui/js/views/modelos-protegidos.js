import { protectedModelsApi } from "../protected-models-api.js";

export async function protectedModelsView(root, _route, { signal } = {}) {
  root.innerHTML = `
    <div class="k-page-head"><h1>Modelos</h1></div>
    <section class="k-card">
      <p data-protected-model-selected>Consultando o modelo atual…</p>
      <p data-protected-catalog-state hidden></p>
      <form class="k-form" data-protected-model-form hidden>
        <label class="k-field">
          <span class="k-label">Modelo dos próximos turnos</span>
          <select class="k-select" name="model"></select>
        </label>
        <button class="k-btn k-btn--primary" type="submit">Salvar modelo</button>
      </form>
      <p role="status" data-protected-model-status></p>
    </section>`;
  const current = root.querySelector("[data-protected-model-selected]");
  const status = root.querySelector("[data-protected-model-status]");
  const form = root.querySelector("[data-protected-model-form]");
  const input = form.elements.model;
  const submit = form.querySelector('button[type="submit"]');

  let payload;
  try {
    payload = await protectedModelsApi.list({ signal });
  } catch {
    if (!signal?.aborted) current.textContent = "Catálogo de modelos indisponível. Recarregue a página.";
    return;
  }
  if (signal?.aborted) return;

  const { models, provider_ready: providerReady, catalog_state: catalogState } = payload;
  let selected = payload.selected;
  const showSelection = () => {
    current.textContent = `Modelo atual · ${selected.provider} · ${selected.model}`;
    if (!selected.available) current.textContent += " · indisponível";
  };
  showSelection();

  if (catalogState === "cache") {
    const notice = root.querySelector("[data-protected-catalog-state]");
    notice.textContent = "Usando o catálogo salvo. A atualização do provedor está indisponível.";
    notice.hidden = false;
  }
  if (!models.length) {
    if (!providerReady) status.textContent = "Provedor indisponível. Verifique a configuração da instalação.";
    else if (catalogState === "unavailable") status.textContent = "Catálogo indisponível. Tente novamente em instantes.";
    else status.textContent = "Nenhum modelo elegível disponível no catálogo.";
    return;
  }

  for (const [index, model] of models.entries()) {
    const label = `${model.name} · ${model.free ? "Gratuito" : "Custo conforme catálogo"}`;
    input.add(new Option(label, String(index)));
  }
  const selectedIndex = models.findIndex((model) =>
    model.model === selected.model && model.provider === selected.provider);
  if (selectedIndex >= 0) input.selectedIndex = selectedIndex;
  form.hidden = false;

  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    if (submit.disabled) return;
    const { provider, model } = models[input.selectedIndex];
    input.disabled = submit.disabled = true;
    status.textContent = "Salvando…";
    try {
      const saved = await protectedModelsApi.select({ provider, model }, { signal });
      if (signal?.aborted) return;
      selected = { ...saved, available: true };
      showSelection();
      status.textContent = "Modelo salvo para os próximos turnos.";
    } catch (error) {
      if (signal?.aborted) return;
      status.textContent = error.status === 422
        ? "A opção ficou indisponível. Recarregue o catálogo."
        : "Não foi possível confirmar a troca. O serviço pode estar indisponível.";
      try {
        const result = await protectedModelsApi.list({ refresh: false, signal });
        if (signal?.aborted) return;
        selected = result.selected;
        showSelection();
      } catch {
        if (!signal?.aborted) current.textContent = "Modelo atual indisponível para consulta.";
      }
    } finally {
      if (!signal?.aborted) input.disabled = submit.disabled = false;
    }
  });
}
