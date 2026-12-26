# Aceite do Chat protegido no destino (E1.4b)

Roteiro para provar, no destino real, os
[critérios da E1.4b](superpowers/specs/2026-11-28-e14b-aprovacoes-do-chat.md#critérios-de-implementação-e-revisão)
antes de usar a escrita aprovada pelo Chat. Seguir o roteiro não muda a stack de
produção. O provisionamento está em
[Composição dedicada da E1.4b](ci-cd-komodo.md#composição-dedicada-da-e14b); aqui
ficam as provas, a ordem delas e o retorno.

**Situação em 26/12/2026: pronta no código, não habilitada.** O destino existe, numa
instância separada no Mac da operadora, sem nenhuma concessão nem pedido de escrita
registrados. As provas passaram num ensaio descartável no servidor, com provedor
sintético. No destino falta a criação aprovada com provedor real. Detalhes em
[Ensaios já feitos](#ensaios-já-feitos).

Desde 25/12, o endereço que atendia essa instância abre o Kairos completo do servidor.
Repetir a etapa 4 no destino exige antes um endereço próprio para ela.

O efeito a provar é pequeno de propósito: criar **um** arquivo, com o nome definido em
`KAIROS_E14B_FILENAME` e o texto fixo `# Anotações` mais quebra de linha (14 bytes).
O executor nunca substitui um arquivo existente. Por isso as recusas são provadas
**antes** da criação: depois dela, qualquer pedido seria recusado só por o arquivo
existir.

## Regras do ensaio

- Pare na primeira divergência, execute `revoke` e registre o que viu.
- Não registre cookies, tokens, chaves, conteúdo do `home` nem links de login.
- Um resultado só conta com a revisão da imagem anotada. Trocar a imagem, os mounts
  ou a VM exige repetir as provas.

## 1. Levantar o que existe (só leitura)

Os comandos rodam num shell **Linux do destino**, com Docker e permissão de
administração. No Mac, isso significa dentro da VM Linux onde o Docker roda, não no
Terminal do macOS.

```sh
uname -sm
docker info --format '{{.Name}} {{.OperatingSystem}} {{.Architecture}}'
docker ps -a --format '{{.Names}} | {{.Status}} | {{.Image}}'
```

O destino serve se:

- nenhum contêiner do runtime legado (`kairos`, `kairos-runtime-broker`) roda nesse
  Docker, e nenhum deles alcança esse Docker ou esse disco por outro caminho;
- a pasta-base fica no disco da própria VM. Uma pasta compartilhada do macOS (em
  `/Users`, por exemplo) não serve: as provas dependem de dono, modo e inode do Linux.

Se a composição já estiver de pé, anote a revisão e pule o provisionamento.

## 2. Preparar o shell

Exporte as variáveis `KAIROS_E14B_*` e `KAIROS_WEB_PROTECTED_PROXY_IP` do
provisionamento, com o mesmo `COMPOSE_PROJECT_NAME` se ele tiver definido um. Na raiz
do checkout, defina os atalhos:

```sh
# bloco: atalhos
base="${KAIROS_E14B_DIRECTORY:?}"
imagem="${KAIROS_E14B_IMAGE:?}"
python=/opt/kairos/.venv/bin/python
dc() { docker compose -f compose.protected-chat.yaml "$@"; }
executor() { dc exec -T protected-executor "$python" -I -B -m kairos_integration.protected_executor "$@"; }
avulso() {
  docker run --rm -i --platform linux/amd64 --network none --read-only --cap-drop ALL \
    --security-opt no-new-privileges --entrypoint "$python" "$@"
}
consulta() {
  avulso --user 12001:12003 -v "$base/state:/protected-state" "$imagem" -I -B - <<'PY'
import sqlite3
db = sqlite3.connect("/protected-state/chat.db")
print("concessões ativas:", db.execute("SELECT count(*) FROM chat_write_scopes WHERE active=1").fetchone()[0])
for state, total in db.execute("SELECT state, count(*) FROM chat_write_intents GROUP BY state"):
    print(f"pedidos {state}: {total}")
PY
}
```

Anote a imagem e confira que o inventário descreve o catálogo atual. As duas linhas
de números têm de ser iguais:

```sh
# bloco: identidade
docker image inspect "$imagem" --format '{{.Id}}'
sudo stat -c '%d %i' "$base/catalog"
sudo python3 -c 'import json,sys; d=json.load(open(sys.argv[1]))["directories"][0]; print(d["device"], d["inode"])' "$base/inventory/workspaces.json"
```

## 3. Barreira de escrita

A sonda recebe de propósito um mount gravável do catálogo e usa a identidade do
runtime legado (`10000`), com o grupo do canal. É o pior caso: mesmo assim, o Linux
tem de recusar.

```sh
# bloco: barreira
avulso --user 10000:12003 --tmpfs /tmp -v "$base/catalog:/catalog" -v "$base/channel:/canal:ro" "$imagem" -I -B - <<'PY'
import os, socket
info = os.stat("/catalog")
print("catálogo", info.st_dev, info.st_ino)
try:
    os.close(os.open("/catalog/sonda", os.O_WRONLY | os.O_CREAT | os.O_EXCL))
    print("FALHOU: a identidade legada gravou no catálogo")
except PermissionError:
    print("ok: gravação recusada")
open("/tmp/controle", "x").close()
print("ok: controle gravado fora do catálogo")
with socket.socket(socket.AF_UNIX) as peer:
    peer.settimeout(3)
    peer.connect("/canal/executor.sock")
    print("canal respondeu:", peer.recv(200))
PY
```

Esperado: os mesmos números da etapa 2, `gravação recusada`, `controle gravado` e a
resposta do canal com `denied`.

O coordenador também não pode ver o catálogo, a chave nem o Docker. Os três têm de
aparecer como `False`:

```sh
dc exec -T protected-web "$python" -I -B -c 'import os; print([os.path.exists(p) for p in ("/catalog", "/protected-key", "/var/run/docker.sock")])'
```

## 4. Transporte e recusas, no navegador

Use uma janela privada do Chrome no Mac e o endereço de `KAIROS_E14B_ORIGIN`. O
certificado tem de ser aceito sem aviso.

| # | Ação | Esperado |
| --- | --- | --- |
| 1 | Entrar e abrir o Chat protegido | Cookie de sessão sem domínio explícito, com `Secure`, `HttpOnly` e `SameSite=Lax` |
| 2 | Enviar uma mensagem de texto comum | Resposta do provedor real; nenhum arquivo criado |
| 3 | **Solicitar criação de arquivo**, sem concessão | `Pedido protegido indisponível ou não autorizado.`, sem botão **Permitir** |
| 4 | Conceder (abaixo), **recarregar a página**, solicitar e escolher **Recusar** | `write_file · Recusada` |
| 5 | Solicitar e esperar mais de 90 s | `write_file · Falha`, com `Execução recusada ou prazo encerrado.` No banco, `expired` |
| 6 | Solicitar e recarregar a página antes de decidir | A página volta sem o pedido e não o reenvia. No banco, `interrupted_not_executed` |
| 7 | Executar `executor revoke`, recarregar e solicitar | A mesma mensagem da linha 3 |

Para conceder por uma hora:

```sh
# bloco: conceder
executor grant --expires-at "$(( $(date +%s) + 3600 ))"
```

Cada concessão invalida a anterior, e uma conexão aberta fica presa à antiga: sempre
recarregue a página depois de conceder ou revogar.

**Depois de cada linha**, o catálogo tem de continuar vazio. `consulta` mostra o estado
gravado no banco, que é a referência: a tela usa a mesma mensagem para várias recusas.

```sh
consulta
sudo ls -la "$base/catalog"
```

Se o modelo não propuser o arquivo, a tentativa não prova recusa nem sucesso. Repita
ou troque o modelo, e anote.

## 5. Criação aprovada, com cópia tirada no meio

Crie antes o destino privado da cópia:

```sh
# bloco: pasta-da-copia
sudo install -d -o 12001 -g 12003 -m 0700 "$base/copia"
```

1. Conceda de novo e recarregue a página.
2. Solicite a criação. Confira na tela o projeto, o destino, o texto completo e
   `14 bytes`. **Não decida ainda.**
3. Dentro dos 90 s, tire a cópia do banco:

   ```sh
   # bloco: copia
   avulso --user 12001:12003 -v "$base/state:/protected-state" -v "$base/copia:/copia" "$imagem" -I -B - <<'PY'
   import os, sqlite3
   os.umask(0o077)
   origem, copia = sqlite3.connect("/protected-state/chat.db"), sqlite3.connect("/copia/chat.db")
   origem.backup(copia)
   print("pendentes na cópia:", copia.execute("SELECT count(*) FROM chat_write_intents WHERE state='pending'").fetchone()[0])
   PY
   ```

   Precisa mostrar `1`. Se mostrar `0`, apague a cópia e repita com outro pedido.
4. Escolha **Permitir** uma vez. A tela mostra `write_file · Concluída` e
   `Arquivo do catálogo criado.`
5. Registre o arquivo e guarde a saída para a etapa 6:

   ```sh
   # bloco: arquivo
   sudo stat -c '%u %a %s bytes inode=%i mtime=%Y' "$base/catalog/${KAIROS_E14B_FILENAME:?}"
   sudo sha256sum "$base/catalog/$KAIROS_E14B_FILENAME" | cut -d' ' -f1
   printf '# Anotações\n' | sha256sum | cut -d' ' -f1
   ```

   Esperado: dono `12001`, modo `600`, 14 bytes e os dois resumos iguais.
6. Espere o turno terminar, recarregue a página e solicite outra vez. O pedido é
   recusado com a mensagem da linha 3, e o inode e o mtime não mudam.

## 6. Reinício e restauração

**Reinício.** A concessão não pode sobreviver:

```sh
# bloco: reinicio
consulta
dc restart protected-executor
dc up -d --wait protected-executor
consulta
```

Esperado: `concessões ativas: 1` antes e `0` depois.

**Restauração.** A cópia foi tirada com o pedido pendente, mas o arquivo foi criado
depois. O banco restaurado não sabe disso, e tem de assumir a dúvida em vez de repetir:

```sh
# bloco: restauracao
dc stop
dc ps --status running --quiet
manutencao() {
  avulso --user 12001:12003 -v "$base/copia:/copia" "$imagem" -I -B \
    -m kairos_state.chat_approval_maintenance --database /copia/chat.db "$1" </dev/null
}
manutencao prepare-restore
manutencao history
```

O `dc ps` não pode listar nada. O preparo responde com `disabled_scopes` e
`uncertain_intents` iguais a `1`, e o histórico traz o pedido como `effect_unknown`.
Se algo falhar, não instale a cópia.

Instale a cópia preservando o banco atual para diagnóstico:

```sh
# bloco: instalar-copia
guarda="$base/anterior-$(date +%Y%m%dT%H%M%S)"
sudo install -d -m 0700 "$guarda"
sudo find "$base/state" -maxdepth 1 -name 'chat.db*' -exec mv -t "$guarda" {} +
sudo install -o 12001 -g 12003 -m 0660 "$base/copia/chat.db" "$base/state/chat.db"
dc up -d --wait protected-executor
consulta
```

Esperado: nenhuma concessão ativa, um pedido `effect_unknown` e, repetindo o bloco de
registro da etapa 5, o mesmo inode, mtime e resumo.

Suba o coordenador com `dc up -d --wait protected-web`, recarregue a página e confirme
que o pedido antigo não reaparece para decisão e que solicitar sem concessão é recusado.

## 7. Encerrar ou desfazer

Ao terminar, aprovado ou não, deixe a escrita desligada:

```sh
# bloco: encerrar
executor revoke
consulta
```

Para retirar tudo, sem apagar dados:

```sh
# bloco: retirar
executor retire
dc down
```

Remova também a rota do Service protegido no proxy **do destino**. A pasta-base, com o
banco anterior e a chave, só deve ser apagada depois que o relatório for aceito.

## 8. Registro

Registre em `docs/superpowers/reports/`, com data, revisão e ID da imagem:

| Prova | Resultado | Observação |
| --- | --- | --- |
| Destino fora do alcance do runtime legado | | |
| Barreira: identidade legada, canal e coordenador | | |
| Transporte: certificado, cookie e texto com provedor real | | |
| Recusas: sem concessão, negada, expirada, desconectada, revogada | | |
| Criação única, com dono, bytes e resumo | | |
| Novo pedido não altera o arquivo | | |
| Reinício desativa a concessão | | |
| Restauração marca `effect_unknown` e não repete | | |

O roteiro não cobre queda do executor no meio da escrita, falha de commit nem disputa
entre processos. Essas provas estão nos testes automatizados
([executor](../tests/test_protected_chat_create.py),
[composição](../tests/test_protected_deployment.py)) e nos ensaios do
[inventário](superpowers/reports/2026-11-30-e14b-inventario-de-escritores.md).

### Ensaios já feitos

Em 26/12/2026, no servidor, com a imagem da revisão `6963914`. Os recursos foram
removidos ao final e a stack de produção não foi alterada.

- **Comandos:** os blocos de terminal das etapas 2, 3, 5, 6 e 7 rodaram num executor
  descartável, sem rede, com um cliente sintético. A saída foi a esperada.
- **Navegador:** Chromium headless, proxy TLS de teste, coordenador e executor reais.
  Passaram o login e o cookie, a recusa de WSS com Origin divergente, as linhas 2 a 7
  da etapa 4, a criação única e a recusa por arquivo já existente, esta com a sessão
  livre e a recusa vinda do executor.

O provedor era sintético, no lugar de um Ollama local, e o certificado era de teste.
Esses ensaios não substituem a prova com provedor real no destino.

Conceder escrita para uso normal é uma decisão da operadora, tomada com a tabela
completa. Este roteiro não autoriza isso sozinho.
