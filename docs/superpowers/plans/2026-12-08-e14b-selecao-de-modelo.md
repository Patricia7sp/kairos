# Seleção de modelo no Chat protegido

> Execução em worktree isolada, com teste de comportamento antes de cada alteração.

**Objetivo** — trocar pela interface o modelo usado pela sessão protegida do Mac.

**Arquitetura** — o coordenador usa seu catálogo de modelos e a seleção persistida da sessão protegida. O serviço captura a referência após admitir cada turno. O dashboard mantém o conjunto de rotas restrito.

**Especificação** — [Seleção de modelo no Chat protegido](../specs/2026-12-08-e14b-selecao-de-modelo-design.md).

## Restrições

- Aceitar apenas o provedor já configurado para a sessão. Quando a implantação usa um modelo gratuito, oferecer somente modelos gratuitos compatíveis com ferramentas. A interface informa a classe de custo.
- Resolver a sessão no servidor. A seleção não administra provedores, credenciais, ferramentas ou aprovações.
- Conservar a referência do turno até o encerramento. Após reinício, pedidos órfãos seguem a reconciliação da E1.4b.

## Entregas

1. **Coordenador.** Em `tests/test_protected_deployment.py`, exercitar consulta autenticada, troca por `POST /api/protected/models`, persistência após recriar o app, origem ausente ou divergente, transporte inválido, referência inelegível e falha de gravação. Implementar as duas operações em `kairos_web/protected_deployment.py` e manter catálogo e seleção no módulo `kairos_web/protected_models.py`.
2. **Turnos e autorização.** No teste com SQLite, WebSocket e executor real de teste, salvar B enquanto A espera decisão. Verificar que a seleção não adiciona nem modifica concessões ou intenções, que a decisão pertence à operação original, que o próximo turno usa B e que reutilizar uma aprovação não funciona. Resolver a seleção de forma assíncrona na fronteira do turno, em `kairos_integration/protected_chat.py` e `kairos_integration/interaction_service.py`. Se uma escolha persistida ficar indisponível, apresentar o erro e deixar a tela selecionar um modelo válido.
3. **Interface.** Usar o shell e os componentes Web existentes. No modo protegido, disponibilizar apenas Chat protegido e Modelos. A tela mostra a seleção, estado do catálogo, fornecedor, custo e confirmação de salvamento. Testar filtragem, persistência após recarregar e falha visível no navegador.
4. **Verificação.** Rodar regressão da E1.4b, teste de SPA, lint e suíte local. Registrar separadamente a evidência no navegador e qualquer verificação remota pendente.
