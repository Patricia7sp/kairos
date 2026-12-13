function baixar(sessao, conteudo, tipo, extensao) {
  const url = URL.createObjectURL(new Blob([conteudo], { type: tipo }));
  try {
    const a = document.createElement("a");
    a.href = url;
    a.download = `kairos-session-${sessao.id}.${extensao}`;
    a.click();
  } finally {
    setTimeout(() => URL.revokeObjectURL(url), 0);
  }
}

export function exportarSessao(sessao, msgs) {
  const conteudo = JSON.stringify({ session: sessao, messages: msgs }, null, 2);
  baixar(sessao, conteudo, "application/json", "json");
}

export function exportarMarkdown(sessao, msgs) {
  const linhas = [`# ${sessao.title || sessao.id}`, "", `- ID: ${sessao.id}`, `- Origem: ${sessao.source}`, ""];
  for (const m of msgs) {
    const papel = m.role || "unknown";
    const titulo = m.tool_name ? `${papel} (${m.tool_name})` : papel;
    const texto = typeof m.content === "string" ? m.content : JSON.stringify(m.content ?? "", null, 2);
    linhas.push(`## ${titulo}`, "", texto, "");
  }
  baixar(sessao, linhas.join("\n"), "text/markdown;charset=utf-8", "md");
}
