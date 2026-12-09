# Seleção de modelo no Chat protegido

Revisão arquitetural incorporada.

## Objetivo

O operador autenticado no Kairos do Mac pode consultar os modelos disponíveis e trocar o modelo da sessão protegida pela interface web. A seleção vale para os próximos turnos e persiste após recarregar a página e reiniciar o coordenador.

## Abordagem

O Kairos já tem uma página de Modelos, um catálogo compartilhado e seleção persistente por conversa. O coordenador E1.4b usa uma aplicação Web própria e hoje fixa o modelo da sessão na configuração da implantação.

- **Reaproveitar a interface e o catálogo com rotas do coordenador protegido.** O servidor já conhece a sessão canônica. A troca usa a persistência da sessão protegida e passa pelo mesmo catálogo e gateway que o coordenador usa nos turnos. É a abordagem proposta para o ambiente de uso pessoal no Mac.
- **Editar a configuração da implantação pelo navegador.** Exigiria dar ao coordenador acesso à configuração administrativa e reiniciar o serviço a cada troca. O valor fornecido pela implantação continua servindo como seleção inicial para sessões que ainda não salvaram uma preferência.
- **Publicar a administração completa do Kairos junto com o Chat protegido.** Recuperaria mais telas de uma vez e ampliaria a superfície acessível. A entrega da seleção requer somente as operações de consultar e selecionar.

## Comportamento

- A navegação protegida oferece **Chat protegido** e **Modelos**. A página mostra o modelo ativo, o provedor e as opções elegíveis. Durante um turno, o acesso à tela Modelos abre outra aba para manter a conexão que aguarda a decisão.
- O servidor exige o cookie autenticado e HTTPS para a consulta e exige também a origem exata da implantação para a troca. Resolve a sessão no servidor e aceita somente a referência do modelo. Os turnos continuam usando a seleção do servidor.
- A troca valida o par provedor e modelo, a presença no catálogo, a compatibilidade declarada com ferramentas e a disponibilidade da credencial. O provedor permitido é o da implantação. Modelos pagos só são oferecidos quando o preço do modelo inicial comprova que a implantação usa um modelo pago. A tela indica o provedor e a classe de custo.
- A seleção é ativada pelo commit da mesma gravação que a persiste. Em trocas simultâneas, prevalece a última gravação concluída. Se uma preferência persistida perder elegibilidade ou credencial, o turno informa a indisponibilidade e a tela continua permitindo escolher um modelo válido. O valor de inicialização vale enquanto a sessão não tiver preferência persistida.
- O turno captura a seleção depois de adquirir seu lease e antes da preparação da primeira inferência. Essa seleção acompanha o turno até terminar, inclusive durante a espera pela decisão humana. Um pedido órfão segue a reconciliação já existente após reinício.
- A troca não cria nem altera concessões, intenções ou decisões. A concessão permanece vinculada à sessão e a decisão à operação original. Um novo turno sempre requer nova decisão para executar sua proposta de escrita.
- Consultar, salvar e iniciar um turno com escolha persistida podem atualizar o catálogo do provedor configurado. Cada coordenador espera um minuto entre atualizações bem-sucedidas e dez segundos para tentar novamente após falha. A atualização dispensa inferência. Uma falha de descoberta mantém o catálogo anterior enquanto ele estiver válido, com o estado informado na tela. Sem um catálogo válido, escolhas persistidas ficam indisponíveis. Se a chamada de inferência recusar a credencial ou o modelo, o turno falha sem roteamento de contingência.
- A seleção afeta a sessão protegida do Mac. A gestão de credenciais, o painel de Skills e a expansão das permissões de escrita pertencem a entregas próprias.

## Aceite

- Seleção de um modelo elegível pela interface, persistência após reinício e uso verificável no próximo turno por um adaptador de teste.
- Seleção recusada com cookie inválido, origem divergente, provedor indisponível ou modelo incompatível. A seleção anterior permanece ativa nesses casos.
- Teste com concessão ativa e um turno aguardando decisão. A troca preserva as permissões, o modelo e a operação do turno em andamento. A decisão original executa o pedido uma única vez, e o turno seguinte exige nova decisão.
- Preferência indisponível permanece visível, e falha de gravação mantém a referência anterior após recarregar e reiniciar.
- Teste no Chrome do Mac pelo endereço privado. O catálogo continua sem concessões de escrita e a produção Linux responde ao healthcheck.
