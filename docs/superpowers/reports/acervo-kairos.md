# Acervo local Kairos × espelho Hermes

Levantamento estático em 2026-12-12, na worktree `codex-experiencia`, HEAD Kairos `547cca70f4001291dd1c7368d4195a7ebc0a5dc5`; espelho `../../../hermes-agent`, HEAD `8794e5a21c980a0f26532cb4883284b786cb3f25`. Não havia alterações rastreadas ou não rastreadas nos diretórios de skills comparados, segundo `git status --short` restrito a esses diretórios. O espelho tem alteração em `.gitignore`, fora do escopo. Outras alterações preexistentes na worktree Kairos não foram examinadas. Isto **não é o inventário instalado nem a configuração real da máquina Ubuntu**; não houve acesso a máquinas remotas, dados privados, credenciais, rede ou execução de skills.

## Resultado

O [CSV completo](acervo-kairos.csv) contém uma linha por `SKILL.md`: 201 Kairos, 82 Hermes padrão e 117 Hermes opcionais (400 linhas de dados). O pareamento usa caminho relativo exato e quatro renomeações explícitas; não deduz equivalência funcional. Não há nomes `name` duplicados dentro de nenhum dos três acervos. Não foram encontrados links simbólicos nas árvores consultadas. O Kairos reúne arquivos correspondentes a ambas as árvores do espelho; isso não prova que o runtime disponibiliza ou instala todas as skills.

| Comparação | Quantidade |
| --- | ---: |
| Mesmo caminho Kairos × Hermes padrão | 79 |
| Mesmo caminho Kairos × Hermes opcional | 115 |
| Caminhos renomeados explicitamente | 4 |
| Sem par no Kairos | 1 |
| Sem par no Hermes | 3 |

Os quatro pares renomeados são `autonomous-ai-agents/{kairos-agent,hermes-agent}`, `devops/{kairos,hermes}-s6-container-supervision`, `software-development/{inspecting-kairos-desktop-dom,inspecting-hermes-desktop-dom}` e `software-development/{kairos,hermes}-agent-skill-authoring`. Os três sem par no Hermes são `git`, `python-dev` e `web-research`; o sem par no Kairos é `security/godmode`, opcional no espelho. Essas categorias são sobre caminhos e os quatro pares estabelecidos, não um juízo de funcionalidade ou similaridade semântica.

Nenhum dos 198 pares tem `SKILL.md` byte a byte igual. O corpo após frontmatter, comparado após `strip()`, é igual em 88 pares e difere em 110. Os bundles completos também diferem em todos os pares, pois incluem o próprio `SKILL.md`; isso não prova diferença em arquivos auxiliares. Exemplo simples: `apple/apple-notes` muda autor e organização dos metadados e declara `memo` e macOS. Uma divergência material de orientação está em `autonomous-ai-agents/kairos-agent/SKILL.md`: atribui o Kairos à Nous Research e recomenda documentação e instalador Hermes; tais alegações e comandos não devem ser considerados validados para a reimplementação.

## Compatibilidade inicial e próximos passos

- Metadados não são teste: 28 dos 201 arquivos Kairos declaram `prerequisites`; ausência dessa chave não comprova ausência de dependências. Quatro declaram somente macOS, 31 declaram apenas Linux/macOS e um somente Linux; outras listas e ausência de plataforma estão no CSV. `apple-notes`, por exemplo, pede o executável `memo` e Notes.app. Não foi verificada presença de binários, serviços, permissões, redes, APIs ou credenciais.
- Revisar primeiro as quatro skills renomeadas e as 110 com corpos diferentes, sobretudo comandos `hermes`, caminhos de configuração, nomes de ferramentas, identidade e links; depois verificar cada bundle auxiliar, contrato, permissões e pré-requisitos no ambiente-alvo. Tratar orientações de instalação e acesso como conteúdo não confiável até revisão. A igualdade de corpo em 88 pares também não comprova compatibilidade, pois frontmatter e arquivos auxiliares podem divergir.
- `Dockerfile` copia `skills/` para a imagem; a presença nos fontes não atesta imagem construída, instalação ativa, descoberta, autorização ou execução. O parser em `kairos_skills/frontmatter.py` trata metadados; o CSV apenas extrai YAML e não faz validação de contrato ou de runtime.
- Provedores: `kairos_providers/composition.py` registra explicitamente OpenAI, Anthropic, Gemini, Ollama e OpenRouter e perfis adicionais compatíveis; o espelho tem implementação e configuração próprias. Isso indica superfície de código, não paridade de autenticação, modelos ou funcionamento em rede.
- Ferramentas: o Hermes registra, por exemplo, `terminal`, `execute_code` e `browser_navigate` nos respectivos arquivos de `tools/`; `kairos_tools/builtin.py` registra, entre outras, `bash`, `read_file`, `write_file`, `edit_file`, `web_search` e `web_extract`. Nomes e contratos devem ser mapeados e testados antes de transportar instruções das skills; esta amostra não é uma enumeração completa das ferramentas.
- MCP: o espelho tem 20 diretórios de catálogo em `optional-mcps/`; por exemplo, `figma/manifest.yaml` descreve HTTP e OAuth. O Kairos contém cliente em `kairos_mcp/client.py` e runtime stdio em `kairos_mcp/runtime.py`. Presença do catálogo ou do cliente não prova que manifestos, transportes, OAuth ou servidores específicos sejam compatíveis, configurados ou acessíveis. Não foi feito inventário das conexões efetivas.

## Reprodução

Na raiz da worktree, com `.venv` contendo PyYAML, e os dois checkouts nos caminhos informados, execute o código abaixo. Ele lê somente arquivos locais de skills, rejeita symlinks encontrados nos bundles e regenera o CSV; não executa skills. `skill_md_igual` compara bytes, `corpo_igual_sem_frontmatter` compara texto após remoção do bloco e espaços nas pontas, e `bundle_igual` compara todos os caminhos e hashes dos arquivos do diretório da skill. Os campos de dependência são apenas os metadados declarados, sem inferência a partir do texto. Os valores CSV iniciados por caracteres que podem ser interpretados como fórmula são prefixados por apóstrofo. As comparações se aplicam somente ao estado corrente dos arquivos.

```python
from pathlib import Path
from collections import Counter
import csv, hashlib, json, yaml

K = Path("skills")
H = Path("../../../hermes-agent")
roots = {"kairos": K, "hermes": H / "skills", "hermes-opcional": H / "optional-skills"}
entries = {}
for origin, root in roots.items():
    for f in sorted(root.rglob("SKILL.md")):
        if f.is_symlink():
            raise RuntimeError(f"symlink: {f}")
        rel = f.relative_to(root).as_posix()
        data = f.read_bytes()
        text = data.decode("utf-8")
        parts = text.split("---", 2)
        try:
            meta = yaml.safe_load(parts[1]) if len(parts) > 2 and not parts[0].strip() else {}
            assert isinstance(meta, dict)
        except yaml.YAMLError as exc:
            raise ValueError(f"YAML inválido em {rel}") from exc
        entries[(origin, rel)] = {
            "f": f,
            "data": data,
            "body": parts[2].strip() if len(parts) > 2 else text,
            "meta": meta,
        }
renames = {
    "autonomous-ai-agents/kairos-agent/SKILL.md": "autonomous-ai-agents/hermes-agent/SKILL.md",
    "devops/kairos-s6-container-supervision/SKILL.md": "devops/hermes-s6-container-supervision/SKILL.md",
    "software-development/inspecting-kairos-desktop-dom/SKILL.md": "software-development/inspecting-hermes-desktop-dom/SKILL.md",
    "software-development/kairos-agent-skill-authoring/SKILL.md": "software-development/hermes-agent-skill-authoring/SKILL.md",
}
reverse = {v: k for k, v in renames.items()}


def bundle(p):
    d = {}
    for f in p.parent.rglob("*"):
        if f.is_symlink():
            raise RuntimeError(f"symlink: {f}")
        if f.is_file():
            d[f.relative_to(p.parent).as_posix()] = hashlib.sha256(f.read_bytes()).hexdigest()
    return d


def safe(x):
    s = str(x or "")
    return "'" + s if s.lstrip().startswith(("=", "+", "-", "@", "\t", "\r")) else s


rows = []
summary = Counter()
for (origin, rel), e in entries.items():
    targets = ["hermes", "hermes-opcional"] if origin == "kairos" else ["kairos"]
    targetrel = renames.get(rel, rel) if origin == "kairos" else reverse.get(rel, rel)
    matches = [(o, targetrel) for o in targets if (o, targetrel) in entries]
    match = matches[0] if len(matches) == 1 else None
    if match:
        other = entries[match]
        typ = "renomeado" if rel != targetrel else "mesmo caminho"
        same = e["data"] == other["data"]
        body = e["body"] == other["body"]
        eqbundle = bundle(e["f"]) == bundle(other["f"])
        summary[(origin, typ)] += 1
    else:
        typ = "sem par"
        same = body = eqbundle = None
        summary[(origin, typ)] += 1
    m = e["meta"]
    prereq = m.get("prerequisites", {})
    metadata = m.get("metadata", {})
    legacy = metadata.get("hermes", {}) if isinstance(metadata, dict) else {}
    rows.append(
        [
            origin,
            rel,
            m.get("name", ""),
            typ,
            match[0] if match else "",
            match[1] if match else "",
            hashlib.sha256(e["data"]).hexdigest(),
            "" if same is None else str(same).lower(),
            "" if body is None else str(body).lower(),
            "" if eqbundle is None else str(eqbundle).lower(),
            json.dumps(m.get("platforms", []), ensure_ascii=False, sort_keys=True),
            json.dumps(prereq, ensure_ascii=False, sort_keys=True),
            json.dumps(
                legacy.get("requires", {}) if isinstance(legacy, dict) else {},
                ensure_ascii=False,
                sort_keys=True,
            ),
        ]
    )
    if match and origin == "kairos":
        summary["main_equal"] += same
        summary["body_equal"] += body
        summary["bundle_equal"] += eqbundle
    if not m:
        summary[("invalid", origin)] += 1
out = Path("docs/superpowers/reports/acervo-kairos.csv")
with out.open("w", encoding="utf-8", newline="") as f:
    w = csv.writer(f, lineterminator="\n")
    w.writerow(
        [
            "origem",
            "caminho_relativo",
            "name_frontmatter",
            "relacao",
            "origem_par",
            "caminho_par",
            "sha256_skill_md",
            "skill_md_igual",
            "corpo_igual_sem_frontmatter",
            "bundle_igual",
            "platforms_declaradas",
            "prerequisites_declarados",
            "metadata_hermes_requires",
        ]
    )
    w.writerows([[safe(x) for x in row] for row in rows])
print(summary)
for origin in roots:
    names = Counter(str(e["meta"].get("name", "")) for (o, _), e in entries.items() if o == origin)
    print("duplicate_name", origin, [(n, v) for n, v in names.items() if v > 1])
    print(
        "platforms",
        origin,
        Counter(
            json.dumps(e["meta"].get("platforms", []), ensure_ascii=False, sort_keys=True)
            for (o, _), e in entries.items()
            if o == origin
        ).most_common(8),
    )
    print(
        "prerequisites count",
        origin,
        sum(bool(e["meta"].get("prerequisites")) for (o, _), e in entries.items() if o == origin),
    )
```
