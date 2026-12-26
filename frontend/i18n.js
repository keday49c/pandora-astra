/* Pandora Astra — i18n PT -> EN (frontend, sem editar app.js).
 *
 * Como funciona:
 *  - Dicionário exato PT->EN + padrões (contagens, datas, números, moeda)
 *    + frases (trechos compostos) + glossário de palavras (último recurso,
 *    só quando o texto tem marcador de português). Sem resíduo PT óbvio.
 *  - MutationObserver traduz texto/atributos (title, placeholder,
 *    aria-label, alt) de tudo que app.js/openhands.js/voice-mode.js/
 *    gameverse.js/baixar.js renderizam depois, quando lang=en.
 *  - Conteúdo do usuário/IA (corpo das mensagens, código, editor de
 *    arquivos, sandbox) NÃO é traduzido por frase/glossário: só strings
 *    de UI exatas e padrões seguros (ex.: "Pensando…", datas).
 *  - Seletor PT|EN visível no topo/sidebar, visitante, telas de acesso,
 *    GameVerse, Baixar, offline, Estúdio 3D e Canvas.
 *  - Persistência: localStorage "pandora-lang" + ?lang=en|pt na URL.
 *    Logado: sincroniza com o perfil (GET /api/v1/auth/me lê
 *    user.language; trocar no seletor faz PATCH /api/v1/profile).
 *    Prioridade: ?lang= > perfil (logado) > localStorage > pt.
 *  - <html lang> vira "en"/"pt-BR"; datas dd/mm/aaaa -> mm/dd/yyyy,
 *    "24 de dezembro de 2026" -> "December 24, 2026", números
 *    1.234,56 -> 1,234.56. Valores em R$ continuam em R$ (preço real
 *    cobrado; só o formato do número muda) — nunca inventar US$.
 *  - window.PandoraI18n expõe { lang, setLang, t, formatNumber,
 *    formatDate, formatMoneyBRL } para as outras frentes.
 *  - Carregar ANTES de app.js (observer pega a primeira renderização).
 */
(function () {
  "use strict";

  /* ================= Dicionário exato PT -> EN ================= */
  var DICT = {
    /* ---- GameVerse console PS5/Xbox ---- */
    "Jogou no console? Traga pra Costa Neon": "Played on console? Bring it to Costa Neon",
    "sem extensão": "no extension",
    "Honesto: PS5 e Xbox não permitem extensão nem app de terceiro dentro do jogo. Mas dá pra usar tudo do GameVerse assim:": "Honest answer: PS5 and Xbox do not allow extensions or third-party apps inside the game. But you can use everything in GameVerse like this:",
    "1 · Grave no console": "1 · Record on the console",
    "2 · Mande pro celular": "2 · Send it to your phone",
    "3 · Envie pelo celular": "3 · Upload from your phone",
    "Ao vivo com placa de captura": "Live with a capture card",
    "Ao vivo com Remote Play": "Live with Remote Play",
    "Formatos e limites": "Formats and limits",
    "Aponte a câmera: abre esta página no celular, entre na mesma conta e envie o clipe em Breaking News ou Corte de Live Longa.": "Point your camera: this page opens on your phone, sign in to the same account and upload the clip in Breaking News or Long Live Cut.",
    "Nada é instalado no console e nenhum servidor de jogo é acessado: só o vídeo que você gravou e enviou, ou a tela que você compartilhou.": "Nothing is installed on the console and no game server is accessed: only the video you recorded and uploaded, or the screen you shared.",
    /* ---- navegação / casca ---- */
    "Início": "Home", "Conversas": "Conversations", "Programação": "Coding",
    "Criar jogo 3D": "Create 3D game", "Projetos": "Projects",
    "Artefatos": "Artifacts", "Estúdios": "Studios",
    "Notificações": "Notifications", "Tarefas": "Tasks", "Consumo": "Usage",
    "Planos": "Plans", "Baixar para Windows": "Download for Windows",
    "Meu perfil": "My profile", "Configurações": "Settings",
    "Admin": "Admin", "Sair": "Sign out", "Entrar": "Sign in",
    "Criar conta grátis": "Create free account", "Criar conta": "Create account",
    "+ Nova conversa": "+ New conversation", "Nova conversa": "New conversation",
    "Recolher menu": "Collapse menu", "Expandir menu": "Expand menu",
    "Fechar menu": "Close menu", "Abrir menu": "Open menu",
    "Navegação principal": "Main navigation", "Navegação móvel": "Mobile navigation",
    "Buscar projetos e conversas…": "Search projects and conversations…",
    "Busca global": "Global search", "Alternar tema claro/escuro": "Toggle light/dark theme",
    "Criar": "Create", "Código": "Code", "Jogo 3D": "3D game", "Jogo 2D": "2D game",
    "Reclamações e Sugestões": "Complaints & Suggestions",
    "Termos de Uso": "Terms of Use", "Termos": "Terms", "Privacidade": "Privacy",
    "Política de Privacidade": "Privacy Policy",
    "OpenHands: sessões de programação com chat, arquivos, preview e executável":
      "OpenHands: coding sessions with chat, files, preview and executable",
    "Criar um jogo 3D jogável no navegador": "Create a 3D game playable in the browser",
    "Astra GameVerse: Breaking News, Wanted AI e Gamer DNA":
      "Astra GameVerse: Breaking News, Wanted AI and Gamer DNA",
    "Baixar o aplicativo Pandora Astra para Windows":
      "Download the Pandora Astra app for Windows",
    "Estado do provedor de IA": "AI provider status", "Abrir meu perfil": "Open my profile",
    "IA: verificando…": "AI: checking…",
    "Pandora Astra — crie projetos, documentos, sites, jogos e automações com IA.":
      "Pandora Astra — create projects, documents, websites, games and automations with AI.",
    /* ---- acesso: login / cadastro / recuperação ---- */
    "Entre na sua conta para continuar.": "Sign in to your account to continue.",
    "Senha": "Password", "Mostrar senha": "Show password",
    "Código MFA (aplicativo autenticador ou recuperação)":
      "MFA code (authenticator app or recovery)",
    "ou": "or", "Continuar com Google": "Continue with Google",
    "Criar conta com Google": "Create account with Google",
    "Ainda não tem conta?": "Don't have an account yet?", "Cadastre-se": "Sign up",
    "Esqueci minha senha": "Forgot my password",
    "Crie a sua conta. Transforme suas ideias em projetos, experiências e resultados.":
      "Create your account. Turn your ideas into projects, experiences and results.",
    "Nome": "Name", "Confirmar senha": "Confirm password",
    "Li e aceito os": "I have read and accept the", "e a": "and the",
    "Quero receber novidades e ofertas da Pandora Astra por e-mail (opcional, descadastro a qualquer momento)":
      "I want to receive Pandora Astra news and offers by email (optional, unsubscribe anytime)",
    "Meu maior interesse": "My main interest", "Tudo um pouco": "A bit of everything",
    "Programação e sistemas": "Programming and systems",
    "Vídeo e imagem": "Video and image", "Automação": "Automation",
    "Planos e preços": "Plans and pricing",
    "Ao continuar com Google, você aceita os": "By continuing with Google, you accept the",
    "e a Privacidade.": "and the Privacy Policy.",
    "Já tem conta?": "Already have an account?",
    "Redefinir senha.": "Reset password.",
    "Digite só a nova senha nos dois campos. Ao salvar, você entra direto — não precisa de nome nem e-mail.":
      "Just type the new password in both fields. When you save, you are signed in right away — no name or email needed.",
    "Nova senha": "New password", "Confirmar nova senha": "Confirm new password",
    "Salvar nova senha e entrar": "Save new password and sign in",
    "Este link vale por até 60 minutos e só funciona uma vez.":
      "This link is valid for up to 60 minutes and works only once.",
    "Voltar para entrar": "Back to sign in",
    "Esqueceu a senha ou não consegue entrar?": "Forgot your password or can't sign in?",
    "Digite o e-mail da sua conta e enviamos um link pessoal de redefinição. O link vale por até 60 minutos, só pode ser usado uma vez e abre uma tela própria só para você definir a nova senha.":
      "Type your account email and we will send a personal reset link. The link is valid for up to 60 minutes, can be used only once, and opens a dedicated screen just for setting your new password.",
    "Enviar link de redefinição": "Send reset link",
    "Não chegou o e-mail? Fale com o suporte:": "Didn't get the email? Contact support:",
    "seu@email.com": "you@email.com", "novo@email.com": "new@email.com",
    /* ---- visitante ---- */
    "O que vamos criar hoje?": "What shall we create today?",
    "Teste agora, sem cadastro: amostra do potencial com qualidade real dos modelos ativos do seletor — GPT-6.3 Astra é a base; Grok 4.7 e Claude Opus 5.6 respondem quando a ativação for concluída (o estado real aparece no seletor, sem promessa de data). São 5 mensagens gratuitas, inclusive nos modos avançados. O limite é de quantidade, não de qualidade. Para projetos, arquivos, jogos e downloads, crie sua conta grátis; para produzir em volume, assine um plano.":
      "Try it now, no sign-up: a sample of the potential with real quality from the active models in the selector — GPT-6.3 Astra is the base; Grok 4.7 and Claude Opus 5.6 respond once activation is complete (the real status shows in the selector, with no promised date). You get 5 free messages, including in the advanced modes. The limit is quantity, not quality. For projects, files, games and downloads, create your free account; to produce at volume, subscribe to a plan.",
    "Você aproveitou suas 5 mensagens de teste.": "You've used your 5 trial messages.",
    "Faça seu cadastro grátis para continuar criando — sua conversa vem junto com você. No plano Free você continua provando a qualidade real: 5 mensagens por dia, 1 projeto, 20 MB e amostras de imagem, vídeo, voz e música. Volume é nos planos pagos.":
      "Create your free account to keep creating — your conversation comes with you. On the Free plan you keep tasting the real quality: 5 messages per day, 1 project, 20 MB and samples of image, video, voice and music. Volume is on the paid plans.",
    "Já tenho conta · Entrar": "I already have an account · Sign in",
    "Descreva o que você quer criar...": "Describe what you want to create...",
    "Modelo": "Model", "Modelo de IA do chat": "Chat AI model",
    "GPT-6.3 Astra (base)": "GPT-6.3 Astra (base)",
    "Grok 4.7 — ativação pendente": "Grok 4.7 — activation pending",
    "Claude Opus 5.6 — ativação pendente": "Claude Opus 5.6 — activation pending",
    "Modo visitante · qualidade real": "Guest mode · real quality",
    "Modo de resposta": "Response mode", "Parar a geração da resposta": "Stop generating the response",
    "■ Parar": "■ Stop", "Enviar": "Send",
    "Ao usar o modo visitante você concorda com os": "By using guest mode you agree to the",
    /* ---- chat / mensagens ---- */
    "Você": "You", "Pensando…": "Thinking…", "Pensando...": "Thinking...",
    "Escreva sua mensagem...": "Write your message...",
    "Sua mensagem": "Your message", "Ações da resposta": "Response actions",
    "Ações da mensagem": "Message actions", "Editar sua mensagem": "Edit your message",
    "Anexos da conversa": "Conversation attachments",
    "▶ Executar no sandbox": "▶ Run in sandbox",
    "isolado · sem rede · cota do plano": "isolated · no network · plan quota",
    "Envie a primeira mensagem para começar.": "Send the first message to get started.",
    "A mensagem não pode ficar vazia.": "The message can't be empty.",
    "Geração interrompida.": "Generation stopped.",
    "Enter envia · Shift+Enter quebra linha": "Enter sends · Shift+Enter for a new line",
    "Buscar conversa": "Search conversation",
    "Buscar por título ou conteúdo das mensagens…": "Search by message title or content…",
    "Nenhuma conversa ainda. Descreva uma ideia no campo acima.":
      "No conversations yet. Describe an idea in the field above.",
    "Mostrar arquivadas": "Show archived", "arquivada": "archived",
    "Conversa arquivada.": "Conversation archived.",
    "Conversa desarquivada.": "Conversation unarchived.",
    "Excluir esta conversa e suas mensagens?": "Delete this conversation and its messages?",
    "Remover este anexo da conversa?": "Remove this attachment from the conversation?",
    "Renomear conversa": "Rename conversation",
    "Ditar por voz (reconhecimento do navegador)": "Dictate by voice (browser recognition)",
    "🎙 Ditar": "🎙 Dictate", "📷 Câmera": "📷 Camera", "Câmera": "Camera",
    "Anexar": "Attach", "Modo": "Mode", "Modo de resposta da IA": "AI response mode",
    "Modelos rápidos": "Quick models", "Serviços": "Services",
    /* ---- home / serviços ---- */
    "Transforme suas ideias em projetos, experiências e resultados.":
      "Turn your ideas into projects, experiences and results.",
    "IA não configurada.": "AI not configured.",
    "Você está na amostra do potencial (Free).": "You're on the potential sample (Free).",
    "assine um plano": "subscribe to a plan",
    "Primeiros passos": "Getting started",
    "Descreva uma ideia no campo acima ou escolha um serviço.":
      "Describe an idea in the field above or pick a service.",
    "Veja o resultado no preview e baixe o ZIP/arquivo.":
      "See the result in the preview and download the ZIP/file.",
    "Entendi, ocultar": "Got it, hide",
    "Descreva, gere o projeto com arquivos, edite, veja o preview e baixe o ZIP.":
      "Describe it, generate the project with files, edit, preview and download the ZIP.",
    "Descrever → Arquivos → Editor → Preview → ZIP": "Describe → Files → Editor → Preview → ZIP",
    "Programar →": "Start coding →",
    "Sessões de programação com chat próprio: descreva, gere os arquivos, edite, veja o preview, baixe o ZIP e gere o executável (.exe/.apk).":
      "Coding sessions with their own chat: describe, generate the files, edit, preview, download the ZIP and build the executable (.exe/.apk).",
    "Sessão → Chat → Arquivos → Preview → ZIP → Executável":
      "Session → Chat → Files → Preview → ZIP → Executable",
    "Abrir OpenHands →": "Open OpenHands →",
    "Criar site/projeto": "Create website/project",
    "Site, landing page ou sistema sob medida.": "Custom website, landing page or system.",
    "Escrever documento": "Write a document",
    "Texto, proposta ou relatório em projeto.": "Text, proposal or report as a project.",
    "Criar jogo 2D": "Create 2D game", "Jogo jogável direto no navegador.":
      "Game playable right in the browser.",
    "Gerar imagem": "Generate image",
    "Imagem PNG real (SDXL local), com fila e download.":
      "Real PNG image (local SDXL), with queue and download.",
    "Criar vídeo": "Create video",
    "Vídeo MP4 com slides, legendas e narração.": "MP4 video with slides, captions and narration.",
    "Voz": "Voice", "Texto vira áudio WAV para baixar.": "Text becomes downloadable WAV audio.",
    "Texto vira áudio WAV real para baixar.": "Text becomes real downloadable WAV audio.",
    "Editor visual, cartaz e exportação PNG.": "Visual editor, poster and PNG export.",
    "Música": "Music", "Faixa procedural em WAV, pronta para baixar.":
      "Procedural WAV track, ready to download.",
    "Estúdio 3D": "3D Studio", "Cenas 3D editáveis, exportação GLTF/OBJ.":
      "Editable 3D scenes, GLTF/OBJ export.",
    "Pesquisa": "Research", "Relatório com fontes dos seus documentos.":
      "Report with sources from your documents.",
    "Fluxos multi-etapa executados pela Pandora.": "Multi-step flows run by Pandora.",
    "Biblioteca de prompts": "Prompt library",
    "Prompts salvos para reusar no chat.": "Saved prompts to reuse in chat.",
    "Exportar Office": "Export Office",
    "▶ Jogar o exemplo 3D": "▶ Play the 3D example",
    "Arena 3D jogável no navegador: colete os cristais e fuja dos drones.":
      "3D arena playable in the browser: collect the crystals and dodge the drones.",
    "Projetos recentes": "Recent projects", "Conversas recentes": "Recent conversations",
    "Sem descrição": "No description", "Nenhum projeto ainda.": "No projects yet.",
    "Nenhum projeto ainda": "No projects yet",
    "Criar primeiro projeto": "Create your first project",
    "disponível": "available", "indisponível": "unavailable", "ativo": "active",
    "ativa": "active", "ativação pendente": "activation pending",
    "atualização disponível": "update available",
    /* ---- ações genéricas ---- */
    "Salvar": "Save", "Cancelar": "Cancel", "Excluir": "Delete", "Editar": "Edit",
    "Fechar": "Close", "Voltar": "Back", "← Voltar": "← Back",
    "Baixar": "Download", "Abrir": "Open", "Atualizar": "Refresh",
    "Duplicar": "Duplicate", "Renomear": "Rename", "Arquivar": "Archive",
    "Restaurar": "Restore", "Remover": "Remove", "Testar": "Test",
    "Executar": "Run", "Executar agora": "Run now", "Filtrar": "Filter",
    "Detalhes": "Details", "Histórico": "History", "Carregar": "Load",
    "Carregando": "Loading", "Carregando…": "Loading…",
    "Tentar de novo": "Try again", "Confirmar": "Confirm", "Continuar": "Continue",
    "Usar": "Use", "Usar no chat": "Use in chat", "Novo": "New",
    "Todos": "All", "Todas": "All", "Nenhum": "None", "Nenhuma": "None",
    "Sim": "Yes", "Não": "No", "sim": "yes", "não": "no",
    "Erro": "Error", "Falha": "Failure", "falhou": "failed", "concluída": "completed",
    "em execução": "running", "pendente": "pending", "pronto": "ready",
    "bloqueado": "blocked", "proprietário": "owner", "Usuário": "User",
    "Plano": "Plan", "Versão": "Version", "versão": "version",
    "Nome do projeto": "Project name", "Descrição (opcional)": "Description (optional)",
    "Título": "Title", "Tipo": "Type", "Formato": "Format", "Tamanho": "Size",
    "Categoria": "Category", "Todas as categorias": "All categories",
    "Todos os tipos": "All types", "Todos os status": "All statuses",
    "Todos os planos": "All plans", "Manual": "Manual", "manual": "manual",
    "Diário": "Daily", "Diário (automático)": "Daily (automatic)",
    "Semanal": "Weekly", "Semanal (automático)": "Weekly (automatic)",
    "Manual (só quando eu executar)": "Manual (only when I run it)",
    "Claro": "Light", "Escuro": "Dark", "Tema": "Theme", "Idioma": "Language",
    "Português (Brasil)": "Portuguese (Brazil)",
    "Ex.: Meu site": "E.g.: My website",
    "Ex.: Sistema da minha loja": "E.g.: My store system",
    "Ex.: Roteiro do vídeo": "E.g.: Video script",
    "Ex.: Cliente X": "E.g.: Client X",
    "Ex.: Resumo semanal de vendas": "E.g.: Weekly sales summary",
    "Ex.: antes da reformulação": "E.g.: before the redesign",
    "Ex.: gerar relatório mensal": "E.g.: generate monthly report",
    "Ex.: destacar valores e prazos": "E.g.: highlight amounts and deadlines",
    "Ex.: contrato, orçamento, jogo 3D…": "E.g.: contract, quote, 3D game…",
    "Ex.: Meu projeto principal se chama…": "E.g.: My main project is called…",
    "Ex.: um farol roxo sobre o mar ao pôr do sol":
      "E.g.: a purple lighthouse over the sea at sunset",
    "Ex.: uma raposa correndo na neve ao amanhecer, câmera acompanhando de lado":
      "E.g.: a fox running in the snow at dawn, camera tracking from the side",
    "Ex.: comercial de uma pizzaria artesanal, forno a lenha, queijo derretendo, família feliz":
      "E.g.: commercial for an artisan pizzeria, wood-fired oven, melting cheese, happy family",
    "Ex.: cartaz de pizzaria com fundo escuro e letras douradas":
      "E.g.: pizzeria poster with dark background and golden letters",
    "Ex.: funk brasileiro, guitarra, metais, 105 bpm, vocal masculino":
      "E.g.: Brazilian funk, guitar, brass, 105 bpm, male vocal",
    "Ex.: Um site para minha barbearia com agendamento, preços e botão de WhatsApp...":
      "E.g.: A website for my barbershop with booking, prices and a WhatsApp button...",
    /* ---- projetos / editor / artefatos ---- */
    "+ Novo projeto": "+ New project", "Criar projeto": "Create project",
    "Projeto com arquivos": "Project with files",
    "Arquivos do projeto": "Project files", "Arquivos": "Files",
    "+ Novo arquivo": "+ New file",
    "Nome do arquivo (ex.: index.html, notas.md)": "File name (e.g.: index.html, notes.md)",
    "Nenhum arquivo ainda.": "No files yet.",
    "Nenhum arquivo ainda: gere o projeto no chat.":
      "No files yet: generate the project in chat.",
    "Selecione ou crie um arquivo para editar.": "Select or create a file to edit.",
    "Carregando arquivo…": "Loading file…", "Carregando versões…": "Loading versions…",
    "Histórico do arquivo": "File history",
    "Nenhuma versão anterior registrada.": "No previous version recorded.",
    "Versão restaurada.": "Version restored.",
    "Restaurar esta versão do arquivo? O conteúdo atual será substituído.":
      "Restore this file version? The current content will be replaced.",
    "Arquivos enviados não são editáveis aqui; baixe o ZIP do projeto para acessá-lo.":
      "Uploaded files aren't editable here; download the project ZIP to access them.",
    "é um arquivo enviado (não editável aqui).": "is an uploaded file (not editable here).",
    "Jogo/site rodando isolado, com CSS e JS do projeto":
      "Game/site running isolated, with the project's CSS and JS",
    "Há alterações não salvas: o preview mostra a versão salva. Salve e clique em Atualizar.":
      "There are unsaved changes: the preview shows the saved version. Save and click Refresh.",
    "Tela cheia": "Full screen",
    "Atualizar preview": "Refresh preview", "Preview do projeto": "Project preview",
    "Preview isolado": "Isolated preview", "Preview isolado do projeto": "Isolated project preview",
    "Editor completo": "Full editor",
    "Baixar ZIP": "Download ZIP", "Baixar executável": "Download executable",
    "Gerar executável": "Build executable",
    "Gerar executável do projeto": "Build project executable",
    "Executável": "Executable", "Executável (.exe / .apk)": "Executable (.exe / .apk)",
    "Transforma este projeto em programa instalável. Build assíncrono com progresso; baixe o arquivo ao concluir.":
      "Turns this project into an installable program. Asynchronous build with progress; download the file when it finishes.",
    "Build real na VM com progresso; baixe ao concluir.":
      "Real build on the VM with progress; download when done.",
    "Build pronto:": "Build ready:", "Builds anteriores": "Previous builds",
    "Checkpoints": "Checkpoints", "Checkpoints do projeto": "Project checkpoints",
    "Criar checkpoint agora": "Create checkpoint now",
    "Nome do checkpoint": "Checkpoint name",
    "Nenhum checkpoint ainda. Use o botão “Checkpoint” para guardar o estado atual.":
      "No checkpoints yet. Use the “Checkpoint” button to save the current state.",
    "Nenhum checkpoint ainda. Editar por prompt cria um automaticamente antes da alteração.":
      "No checkpoints yet. Editing by prompt creates one automatically before the change.",
    "Pontos de restauração do projeto inteiro. Restaurar volta os arquivos ao estado do checkpoint.":
      "Restore points for the whole project. Restoring returns the files to the checkpoint state.",
    "Avaliar projeto": "Evaluate project", "Projeto para avaliar": "Project to evaluate",
    "Ver verificações de qualidade": "View quality checks",
    "Qualidade: nenhum problema encontrado.": "Quality: no problems found.",
    "Terminal seguro + logs": "Safe terminal + logs",
    "Comando do terminal seguro (somente leitura)": "Safe terminal command (read-only)",
    "Somente leitura, sem shell no servidor: comandos fora da lista são recusados, nunca executados.":
      "Read-only, no server shell: commands outside the list are refused, never executed.",
    "+ Novo artefato": "+ New artifact", "Criar primeiro artefato": "Create your first artifact",
    "Nenhum artefato ainda.": "No artifacts yet.",
    "Documentos, textos e códigos gerados ou salvos por você, com versão, duplicação e download.":
      "Documents, texts and code generated or saved by you, with versioning, duplication and download.",
    "Conteúdo do artefato": "Artifact content",
    "Escreva o conteúdo do artefato…": "Write the artifact content…",
    "Artefato excluído.": "Artifact deleted.",
    "Abrir em Artefatos": "Open in Artifacts", "← Artefatos": "← Artifacts",
    "← Conversas": "← Conversations", "← Projetos": "← Projects",
    "Documento": "Document", "Texto": "Text", "Código": "Code",
    "Dados (JSON)": "Data (JSON)", "Outro": "Other",
    "Exportar Office": "Export Office", "Exportar e baixar": "Export and download",
    "Documento avulso vira DOCX/XLSX/PPTX/PDF/CSV. Artefatos também têm botão DOCX na lista de Artefatos.":
      "A standalone document becomes DOCX/XLSX/PPTX/PDF/CSV. Artifacts also have a DOCX button in the Artifacts list.",
    "Documento de origem (seus artefatos)": "Source document (your artifacts)",
    "— colar texto abaixo —": "— paste text below —",
    "…ou cole o texto do documento": "…or paste the document text",
    "Conteúdo (Markdown ou texto)": "Content (Markdown or text)",
    "# Título\nTexto do documento…": "# Title\nDocument text…",
    "Ver documento gerado": "View generated document",
    "Exportar para Word": "Export to Word", "Formato Office": "Office format",
    /* ---- programação / OpenHands ---- */
    "Programação, sites, documentos, jogos 2D e 3D e automações":
      "Coding, websites, documents, 2D and 3D games and automations",
    "Descreva o que quer criar…": "Describe what you want to create…",
    "Descreva o que você quer construir. Ex.: “Um sistema de agendamento para barbearia com horários, preços e botão de WhatsApp.”":
      "Describe what you want to build. E.g.: “A booking system for a barbershop with schedules, prices and a WhatsApp button.”",
    "Descreva o que você quer construir e edite este arquivo.":
      "Describe what you want to build and edit this file.",
    "Descreva o que você quer construir. A Pandora Astra cria o projeto com arquivos para você editar, ver o preview e baixar o ZIP.":
      "Describe what you want to build. Pandora Astra creates the project with files for you to edit, preview and download as ZIP.",
    "Descreva o que você quer construir.": "Describe what you want to build.",
    "Criar projeto com código": "Create project with code",
    "Projeto de código criado. Edite, veja o preview e baixe o ZIP.":
      "Code project created. Edit, preview and download the ZIP.",
    "Crie um projeto de código:": "Create a code project:",
    "Sessões OpenHands": "OpenHands sessions",
    "Programação com sessões próprias": "Coding with dedicated sessions",
    "Arquivos, preview, terminal e executável": "Files, preview, terminal and executable",
    "+ Nova sessão OpenHands": "+ New OpenHands session", "Nova sessão": "New session",
    "Comece uma sessão OpenHands": "Start an OpenHands session",
    "Crie a sessão ao lado (ou continue um projeto existente) e descreva o que quer construir no chat próprio dela.":
      "Create the session on the side (or continue an existing project) and describe what you want to build in its own chat.",
    "Descreva no chat da sessão, gere os arquivos, edite na árvore, veja o preview isolado, baixe o ZIP e gere o executável (.exe/.apk). Cada edição por prompt cria um checkpoint antes.":
      "Describe it in the session chat, generate the files, edit in the tree, see the isolated preview, download the ZIP and build the executable (.exe/.apk). Each prompt edit creates a checkpoint first.",
    "Chat da sessão OpenHands": "OpenHands session chat",
    "Ou continuar um projeto existente": "Or continue an existing project",
    "— gerar projeto novo —": "— generate a new project —",
    "Nenhuma sessão ainda. Crie a primeira ao lado e descreva o que quer construir.":
      "No sessions yet. Create the first one on the side and describe what you want to build.",
    "Nenhuma sessão ativa agora.": "No active session right now.",
    "Excluir sessão": "Delete session",
    "Apaga a sessão e o chat; o projeto e os arquivos ficam":
      "Deletes the session and chat; the project and files remain",
    "Edição por prompt no projeto da sessão": "Prompt editing in the session project",
    "O preview aparece depois da primeira geração.": "The preview appears after the first generation.",
    "Roda isolado (origem opaca): o código gerado não acessa sua conta nem a API.":
      "Runs isolated (opaque origin): the generated code can't access your account or the API.",
    "Gere o projeto primeiro; depois escolha Windows (.exe) ou Android (.apk) aqui.":
      "Generate the project first; then choose Windows (.exe) or Android (.apk) here.",
    "IA não configurada: modelo estruturado rotulado":
      "AI not configured: labeled structured model",
    "Abrir em nova aba": "Open in new tab",
    "Excluir esta sessão OpenHands e o chat dela?":
      "Delete this OpenHands session and its chat?",
    /* ---- estúdios ---- */
    "Ferramentas de criação da Pandora Astra, ligadas às APIs reais. O que estiver indisponível mostra o motivo e a etapa.":
      "Pandora Astra creation tools, wired to the real APIs. Anything unavailable shows the reason and the stage.",
    "Automático (qualidade / edição)": "Automatic (quality / editing)",
    "Rápido · FLUX.2 Klein 4B": "Fast · FLUX.2 Klein 4B",
    "Qualidade máxima · Qwen-Image-2512 FP8": "Maximum quality · Qwen-Image-2512 FP8",
    "Edição · Qwen-Image-Edit-2511 FP8": "Editing · Qwen-Image-Edit-2511 FP8",
    "Descrição da imagem": "Image description",
    "Imagem para editar (opcional)": "Image to edit (optional)",
    "PNG ultra-realista: GPT-6.3 dirige o prompt e o motor local gera na GPU A10. Rápido = FLUX.2 Klein 4B; qualidade máxima = Qwen-Image-2512 FP8; edição = Qwen-Image-Edit-2511 FP8 (envie uma imagem). Fallback SDXL é sempre rotulado no resultado.":
      "Ultra-realistic PNG: GPT-6.3 directs the prompt and the local engine generates on the A10 GPU. Fast = FLUX.2 Klein 4B; maximum quality = Qwen-Image-2512 FP8; editing = Qwen-Image-Edit-2511 FP8 (upload an image). SDXL fallback is always labeled in the result.",
    "Quadrada 1024×1024": "Square 1024×1024",
    "Quadrada máxima 1328×1328 (Qwen)": "Maximum square 1328×1328 (Qwen)",
    "Horizontal máxima 1664×928 (Qwen)": "Maximum landscape 1664×928 (Qwen)",
    "Vertical máxima 928×1664 (Qwen)": "Maximum portrait 928×1664 (Qwen)",
    "Retrato 832×1216": "Portrait 832×1216", "Paisagem 1216×832": "Landscape 1216×832",
    "Horizontal 16:9 · 1344×768": "Landscape 16:9 · 1344×768",
    "Vertical 9:16 · 768×1344": "Portrait 9:16 · 768×1344",
    "Descreva o vídeo (IA)": "Describe the video (AI)",
    "Narração (opcional, vira voz no vídeo)": "Narration (optional, becomes voice in the video)",
    "Duração IA (segundos)": "AI duration (seconds)",
    "Imagem de primeiro frame (opcional)": "First-frame image (optional)",
    "Gerar vídeo com IA": "Generate video with AI",
    "Vídeo IA: descreva e o GPT-6.3 escreve o roteiro, o SDXL gera as cenas na GPU e a montagem sai em 1920×1080/1080×1920 com movimento e transições. Ou monte por slides de texto abaixo.":
      "AI video: describe it and GPT-6.3 writes the script, SDXL generates the scenes on the GPU and the edit comes out in 1920×1080/1080×1920 with motion and transitions. Or build from text slides below.",
    "Descreva o clipe Wan2.2": "Describe the Wan2.2 clip",
    "Formato Wan2.2": "Wan2.2 format", "Wan2.2 (principal):": "Wan2.2 (main):",
    "Gerar clipe Wan2.2": "Generate Wan2.2 clip",
    "16:9 (horizontal)": "16:9 (landscape)", "9:16 (vertical)": "9:16 (portrait)",
    "1:1 (quadrado)": "1:1 (square)",
    "Criar vídeo de slides": "Create slide video",
    "Slides (uma legenda por linha, máx. 30)": "Slides (one caption per line, max. 30)",
    "Abertura\nO problema\nA solução": "Opening\nThe problem\nThe solution",
    "3 cenas": "3 scenes", "5 cenas": "5 scenes", "8 cenas": "8 scenes",
    "Vídeo pronto em Artefatos.": "Video ready in Artifacts.",
    "Gerar voz": "Generate voice",
    "Escreva o que a voz deve falar…": "Write what the voice should say…",
    "Arquivo de áudio": "Audio file", "Transcrever": "Transcribe",
    "Baixar WAV": "Download WAV", "Baixar MP4": "Download MP4",
    "Baixar PNG": "Download PNG", "Baixar GLTF": "Download GLTF",
    "Abrir editor Canvas": "Open Canvas editor",
    "Editor visual, cartaz por descrição e exportação PNG/SVG/PDF.":
      "Visual editor, poster from a description and PNG/SVG/PDF export.",
    "Cartaz por descrição (IA)": "Poster from description (AI)",
    "Gerar cartaz": "Generate poster",
    "Descreva a música (IA)": "Describe the music (AI)",
    "Letra (opcional; vazio = instrumental)": "Lyrics (optional; empty = instrumental)",
    "Estilo (procedural / base do prompt)": "Style (procedural / prompt base)",
    "Automático (IA se instalada; senão procedural rotulado)":
      "Automatic (AI if installed; otherwise labeled procedural)",
    "Só IA generativa": "Generative AI only",
    "Só procedural (código, não é IA)": "Procedural only (code, not AI)",
    "Clássica": "Classical", "Eletrônica": "Electronic", "Ambiente": "Ambient",
    "Gerar música": "Generate music",
    "Pode fechar esta tela: a faixa fica em Música quando concluir.":
      "You can close this screen: the track will be in Music when it finishes.",
    "Abrir Estúdio 3D": "Open 3D Studio",
    "Baixar cena de exemplo (GLTF)": "Download sample scene (GLTF)",
    "O que pesquisar": "What to research",
    "Busca nos seus projetos, artefatos e memórias e monta um relatório com fontes.":
      "Searches your projects, artifacts and memories and builds a report with sources.",
    "Pesquisar e gerar relatório": "Research and generate report",
    "Ver relatório": "View report", "Abrir relatório em Artefatos": "Open report in Artifacts",
    "Executando… gerando o relatório.": "Running… generating the report.",
    "Gerar prompt": "Generate prompt", "Salvar prompt": "Save prompt",
    "Nenhum prompt salvo ainda.": "No saved prompts yet.",
    "Instrução (opcional)": "Instruction (optional)",
    "Resumo em uma frase": "One-sentence summary",
    /* ---- automações / flow ---- */
    "Automações": "Automations", "Criar automação": "Create automation",
    "Nome da automação": "Automation name",
    "Nenhuma automação ainda. Crie a primeira acima: escolha um documento (ou cole o texto), dê um nome e clique em “Criar automação”. Depois use “Executar agora”.":
      "No automations yet. Create the first one above: pick a document (or paste the text), give it a name and click “Create automation”. Then use “Run now”.",
    "Você ainda não tem automações. Crie uma na área de Automações para usar este nó.":
      "You don't have automations yet. Create one in the Automations area to use this node.",
    "Relatório automático de um documento, manual ou agendado (diário/semanal), com histórico.":
      "Automatic document report, manual or scheduled (daily/weekly), with history.",
    "Cole aqui o documento que a automação vai resumir/relatar":
      "Paste here the document the automation will summarize/report on",
    "Excluir esta automação e o histórico dela?": "Delete this automation and its history?",
    "Fluxos salvos": "Saved flows", "Nome do fluxo": "Flow name",
    "Entrada do fluxo": "Flow input",
    "Arraste os nós, ligue a saída de um na entrada do próximo e execute: as conexões definem a ordem das etapas (o número em cada nó). Execução sequencial, sem ramificação: a condição para o fluxo ou pula o próximo nó. Variáveis:":
      "Drag the nodes, connect one node's output to the next node's input and run: the connections define the step order (the number on each node). Sequential execution, no branching: the condition stops the flow or skips the next node. Variables:",
    "Ligar: arraste do ponto de saída (direita do nó) até outro nó, ou toque no ponto e depois no nó de destino. Clique numa conexão ou nó e use Excluir seleção (ou tecla Delete). Setas do teclado movem o nó selecionado.":
      "Connect: drag from the output point (right side of the node) to another node, or tap the point and then the target node. Click a connection or node and use Delete selection (or the Delete key). Arrow keys move the selected node.",
    "Selecione um nó para editar os campos dele, ou adicione um nó na paleta acima.":
      "Select a node to edit its fields, or add a node from the palette above.",
    "Adicionar nó": "Add node", "Excluir nó": "Delete node", "Duplicar nó": "Duplicate node",
    "Condição": "Condition", "Espera": "Wait", "Resultado": "Result",
    "Contém o trecho": "Contains the text", "Se não contiver": "If it doesn't contain",
    "Diferenciar maiúsculas/minúsculas": "Case sensitive",
    "Conteúdo (template)": "Content (template)", "Conteúdo": "Content",
    "Parar o fluxo aqui": "Stop the flow here", "Pular o próximo nó": "Skip the next node",
    "Salvar e executar": "Save and run",
    "Nenhuma execução ainda.": "No runs yet.",
    "Nenhuma execução ainda. Clique em “Salvar e executar”.":
      "No runs yet. Click “Save and run”.",
    "Carregue ou salve um fluxo para ver o histórico (status, tempo e relatório de cada execução).":
      "Load or save a flow to see the history (status, time and report of each run).",
    "Histórico de execuções deste fluxo": "Run history for this flow",
    "✓ Fluxo concluído": "✓ Flow completed", "Fluxo concluído.": "Flow completed.",
    "✕ Fluxo falhou": "✕ Flow failed",
    "A cota desta execução foi reembolsada. Etapas já concluídas mantêm o consumo real delas.":
      "This run's quota was refunded. Steps already completed keep their real usage.",
    "Agora toque no nó de destino para ligar.": "Now tap the target node to connect.",
    "Um nó não pode ligar nele mesmo.": "A node can't connect to itself.",
    "Excluir este fluxo salvo?": "Delete this saved flow?",
    "Entrada": "Input", "Saída: arraste para ligar": "Output: drag to connect",
    /* ---- marketplace / extensões ---- */
    "Agentes e extensões": "Agents and extensions",
    "Abrir Marketplace de agentes e extensões": "Open the agents and extensions Marketplace",
    "Agentes e extensões prontos da Pandora Astra: são modelos de prompt aprovados por você, sem cobrança avulsa. Instalar usa a cota de extensões do seu plano; enviar o prompt ao chat usa a sua cota diária de IA, como qualquer mensagem.":
      "Ready-made Pandora Astra agents and extensions: prompt templates approved by you, with no separate charge. Installing uses your plan's extension quota; sending the prompt to chat uses your daily AI quota, like any message.",
    "Extensões declarativas com permissões aprovadas por você (sem código arbitrário no servidor).":
      "Declarative extensions with permissions approved by you (no arbitrary code on the server).",
    "Buscar no marketplace": "Search the marketplace",
    "Buscar agente ou extensão…": "Search agent or extension…",
    "Só instalados": "Installed only", "Instalar": "Install",
    "Instalar do manifesto": "Install from manifest", "Instalar exemplo": "Install example",
    "Ver manifesto de exemplo": "View sample manifest",
    "Manifesto JSON (instalar extensão sua)": "JSON manifest (install your own extension)",
    "Nenhuma extensão instalada.": "No extensions installed.",
    "Suas extensões fora do catálogo": "Your extensions outside the catalog",
    "Cota de extensões instaladas": "Installed extensions quota",
    "declarativo · sem código arbitrário": "declarative · no arbitrary code",
    "Remover esta extensão da sua conta?": "Remove this extension from your account?",
    "Nenhum item encontrado com esses filtros.": "No items found with these filters.",
    /* ---- memória / tarefas / notificações / consumo ---- */
    "Memória": "Memory", "Nova memória": "New memory", "Adicionar memória": "Add memory",
    "Informações que você guarda para a Pandora Astra lembrar.":
      "Information you save for Pandora Astra to remember.",
    "Nenhuma memória ainda. Adicione a primeira abaixo.":
      "No memories yet. Add the first one below.",
    "Só as memórias ativadas entram no contexto": "Only enabled memories enter the context",
    "das respostas; as desativadas ficam salvas, mas não são usadas.":
      "of the responses; disabled ones stay saved but aren't used.",
    "Excluir esta memória?": "Delete this memory?",
    "Nenhuma tarefa ainda. Exportações ZIP e chamadas de IA aparecem aqui.":
      "No tasks yet. ZIP exports and AI calls show up here.",
    "Tarefas concluídas/falhas": "Completed/failed tasks",
    "Nenhuma notificação por aqui.": "No notifications around here.",
    "Marcar todas como lidas": "Mark all as read", "Lida": "Read",
    "Carregando notificações…": "Loading notifications…",
    "Preferências de notificação": "Notification preferences",
    "Receber avisos de": "Receive alerts about",
    "Mensagens de IA hoje": "AI messages today",
    "Mensagens de IA usadas hoje / cota do seu plano":
      "AI messages used today / your plan quota",
    "Histórico de uso (ledger)": "Usage history (ledger)",
    "Nenhum consumo registrado ainda.": "No usage recorded yet.",
    "Uso por modelo": "Usage by model", "Uso por serviço": "Usage by service",
    "Tokens de entrada": "Input tokens", "Tokens de saída": "Output tokens",
    "Tokens entrada": "Input tokens", "Tokens saída": "Output tokens",
    "Tokens hoje": "Tokens today", "Tokens no total": "Total tokens",
    "Custo monetário (modelos)": "Monetary cost (models)",
    "Respostas com usage": "Responses with usage",
    "Nenhuma resposta com usage de tokens registrado ainda.":
      "No response with recorded token usage yet.",
    "Total por tipo": "Total by type", "Por plano": "By plan",
    "Por serviço": "By service", "Por usuário": "By user", "Por página": "By page",
    /* ---- planos / checkout ---- */
    "Preços e cotas": "Pricing and quotas", "Comparar cotas": "Compare quotas",
    "Escolha a potência da sua Pandora Astra. Preços em reais, por mês, sem fidelidade. Pague com Pix, boleto ou cartão.":
      "Choose your Pandora Astra power. Prices in Brazilian reais, per month, no lock-in. Pay with Pix, boleto or card.",
    "Qualidade igual em todos os planos": "Same quality on every plan",
    "Qualidade real dos modelos ativos, sem versão fraca; limite é de quantidade":
      "Real quality from the active models, no weaker version; the limit is quantity",
    "Amostra do potencial: qualidade real, limites de quantidade":
      "Sample of the potential: real quality, quantity limits",
    "Para começar a criar com IA": "To start creating with AI",
    "Para criadores e freelancers": "For creators and freelancers",
    "Para profissionais e uso intenso": "For professionals and heavy use",
    "Potência máxima para produção": "Maximum power for production",
    "Para empresas e equipes": "For companies and teams",
    "Mais popular": "Most popular", "/mês": "/mo",
    "mensagens de IA por dia": "AI messages per day",
    "IA/gerações por dia": "AI/generations per day",
    "Modos avançados Pro/Ultra/Auto por dia": "Advanced Pro/Ultra/Auto modes per day",
    "Imagens por dia": "Images per day", "Vídeos por dia": "Videos per day",
    "Vozes / transcrições / músicas por dia": "Voices / transcriptions / songs per day",
    "Armazenamento": "Storage", "Armazenamento (GB)": "Storage (GB)",
    "Amostra: 2 modos avançados/dia, 5 imagens/dia, 1 vídeo/dia, 1 música/dia":
      "Sample: 2 advanced modes/day, 5 images/day, 1 video/day, 1 song/day",
    "Plano atual e cotas": "Current plan and quotas",
    "Ver planos": "View plans", "Ver planos / upgrade": "View plans / upgrade",
    "Limite do plano atingido": "Plan limit reached",
    "Plano pago só libera com pagamento confirmado.":
      "Paid plans unlock only after payment is confirmed.",
    "Confira seu plano e cotas em Planos; o Free é a amostra do potencial (qualidade real, limites de quantidade) e o plano pago só libera após o pagamento confirmado.":
      "Check your plan and quotas in Plans; Free is the sample of the potential (real quality, quantity limits) and paid plans unlock only after payment is confirmed.",
    "Escolha como pagar. Você será levado ao pagamento seguro do provedor; nenhuma cobrança acontece nesta tela.":
      "Choose how to pay. You'll be taken to the provider's secure payment; no charge happens on this screen.",
    "Pix, boleto ou cartão": "Pix, boleto or card", "Cartão de crédito": "Credit card",
    "Pagamento:": "Payment:", "Pagamentos": "Payments", "Assinaturas": "Subscriptions",
    "Intenções de checkout": "Checkout intents",
    /* ---- perfil / configurações / segurança ---- */
    "Suas informações, preferências, plano e segurança.":
      "Your information, preferences, plan and security.",
    "Dados e preferências": "Data and preferences",
    "Nome de exibição": "Display name", "Seu nome": "Your name", "Bio": "Bio",
    "Conte um pouco sobre você e seus projetos…": "Tell us a bit about you and your projects…",
    "Foto de perfil": "Profile photo", "Remover foto": "Remove photo",
    "Enviar foto": "Upload photo", "PNG, JPG, GIF ou WebP até 3 MB":
      "PNG, JPG, GIF or WebP up to 3 MB",
    "Remover sua foto de perfil?": "Remove your profile photo?",
    "Salvar perfil": "Save profile",
    "Modo padrão da IA": "Default AI mode", "Tom da IA": "AI tone",
    "Amigável": "Friendly", "Direto": "Direct", "Formal": "Formal",
    "Criativo": "Creative", "Técnico": "Technical",
    "Segurança (MFA e e-mail)": "Security (MFA and email)",
    "Verificação em duas etapas (MFA)": "Two-step verification (MFA)",
    "MFA ativo.": "MFA active.", "Ativar MFA": "Enable MFA", "Desativar": "Disable",
    "1. Gerar chave": "1. Generate key", "2. Ativar MFA": "2. Enable MFA",
    "Adicione no autenticador (mostrado uma única vez):":
      "Add it to your authenticator (shown only once):",
    "Depois digite o código gerado e clique em Ativar MFA.":
      "Then type the generated code and click Enable MFA.",
    "Código do aplicativo autenticador": "Authenticator app code",
    "Código do autenticador": "Authenticator code",
    "Sua senha (para ativar/desativar MFA)": "Your password (to enable/disable MFA)",
    "Passo a passo: clique em Gerar chave, adicione a chave no Google Authenticator (ou similar), digite o código de 6 dígitos e clique em Ativar MFA. Guarde os códigos de recuperação.":
      "Step by step: click Generate key, add the key to Google Authenticator (or similar), type the 6-digit code and click Enable MFA. Keep the recovery codes safe.",
    "Guarde os códigos de recuperação (mostrados uma única vez):":
      "Keep the recovery codes safe (shown only once):",
    "Trocar e-mail": "Change email", "Novo e-mail": "New email",
    "Senha atual": "Current password", "Sua senha atual": "Your current password",
    "Sua senha": "Your password",
    "Enviamos um link de confirmação para o novo e-mail; a troca só vale depois de confirmar.":
      "We sent a confirmation link to the new email; the change only takes effect after you confirm.",
    "Reenviar verificação de e-mail": "Resend email verification",
    "Trocar senha": "Change password",
    "Sessões": "Sessions", "Sessões ativas agora": "Active sessions now",
    "Este dispositivo": "This device",
    "Sair dos outros dispositivos": "Sign out other devices",
    "Sair de todos": "Sign out everywhere",
    "Sair de todos os dispositivos, incluindo este?":
      "Sign out of all devices, including this one?",
    "Meus dados": "My data", "Exportar meus dados": "Export my data",
    "Exportar e baixar": "Export and download",
    "Ajuda e suporte": "Help and support",
    "Excluir conta": "Delete account", "Excluir minha conta": "Delete my account",
    "Apaga conta, projetos, conversas, arquivos e memórias. Não tem volta. Assinatura ativa deve ser cancelada antes.":
      "Deletes account, projects, conversations, files and memories. There's no going back. An active subscription must be canceled first.",
    "Digite EXCLUIR para confirmar": "Type EXCLUIR to confirm",
    "Excluir sua conta e todos os dados? Não tem volta.":
      "Delete your account and all data? There's no going back.",
    "Workspaces": "Workspaces", "Novo workspace": "New workspace",
    "Nenhum workspace.": "No workspaces.",
    "Organizar": "Organize",
    /* ---- feedback ---- */
    "Fale com a gente:": "Talk to us:",
    "Conte pra gente. Você recebe um número de protocolo e respondemos pelo e-mail de contato.":
      "Tell us. You'll get a protocol number and we'll reply to your contact email.",
    "Assunto": "Subject", "Reclamação": "Complaint", "Sugestão": "Suggestion",
    "Dúvida": "Question", "Elogio": "Compliment", "Outro": "Other",
    "E-mail de contato": "Contact email", "Mensagem": "Message",
    "Mensagem (opcional)": "Message (optional)",
    "Descreva o que aconteceu ou sua ideia…": "Describe what happened or your idea…",
    "Salvar e reenviar": "Save and resend",
    "Ao enviar, tratamos seu nome, e-mail e mensagem para responder e melhorar o serviço, conforme a":
      "When you send, we process your name, email and message to reply and improve the service, under the",
    "Nenhuma reclamação ou sugestão ainda.": "No complaints or suggestions yet.",
    "Responder / registrar atendimento": "Reply / log support",
    "Resposta enviada ao e-mail de contato ao marcar Respondida…":
      "Reply sent to the contact email when marked as Answered…",
    /* ---- admin ---- */
    "Painel Admin": "Admin Panel", "Abrir Painel Admin": "Open Admin Panel",
    "Máquina agora": "Machine now", "Recursos da máquina": "Machine resources",
    "Recursos da máquina ao vivo": "Live machine resources",
    "Processadores lógicos da VM": "VM logical processors",
    "Memória livre / total da VM": "VM free / total memory",
    "GPU da VM (imagem/vídeo; builds rodam na CPU)":
      "VM GPU (image/video; builds run on CPU)",
    "Fila adaptativa do governor, sem trava global":
      "Governor adaptive queue, no global lock",
    "Medindo CPU, RAM, GPU, disco e filas…": "Measuring CPU, RAM, GPU, disk and queues…",
    "Medição indisponível neste servidor.": "Measurement unavailable on this server.",
    "Carregando dados reais…": "Loading real data…",
    "Sem dados.": "No data.", "Sem dados ainda.": "No data yet.",
    "Sem registros.": "No records.", "Nada encontrado.": "Nothing found.",
    "Ativos": "Active", "Bloqueados": "Blocked", "Usuários por plano": "Users by plan",
    "Visitas em tempo real": "Real-time visits", "Views hoje": "Views today",
    "Views total": "Total views", "Ativos agora por página": "Active now by page",
    "Jobs": "Jobs", "Jobs: todos": "Jobs: all", "Jobs por status": "Jobs by status",
    "Nenhum job com falha.": "No failed jobs.",
    "Erros recentes": "Recent errors", "Erros HTTP recentes": "Recent HTTP errors",
    "Nenhum erro recente registrado.": "No recent errors recorded.",
    "Alertas (OWNER)": "Alerts (OWNER)", "Alertas externos": "External alerts",
    "Nenhum alerta registrado.": "No alerts recorded.",
    "Verificar alertas agora": "Check alerts now",
    "Webhooks recebidos": "Webhooks received", "Webhooks recentes": "Recent webhooks",
    "Ledger recente": "Recent ledger",
    "Observabilidade": "Observability", "Observabilidade (processo)": "Observability (process)",
    "Health detalhado (proprietário)": "Detailed health (owner)",
    "Sem latências medidas ainda.": "No measured latencies yet.",
    "Qualidade e performance": "Quality and performance",
    "Performance (OWNER)": "Performance (OWNER)",
    "Plano de melhoria automática": "Automatic improvement plan",
    "Backup (OWNER)": "Backup (OWNER)", "Backup automático (VM)": "Automatic backup (VM)",
    "Status do backup indisponível.": "Backup status unavailable.",
    "Nenhum backup ainda no destino.": "No backup at the destination yet.",
    "Nenhum backup listado no destino.": "No backup listed at the destination.",
    "Manutenção": "Maintenance", "Modo manutenção": "Maintenance mode",
    "Modo manutenção ligado.": "Maintenance mode on.",
    "Ligar manutenção": "Turn on maintenance",
    "Quando ligado, usuários comuns recebem aviso de manutenção; você (proprietário), login, termos, privacidade e webhooks continuam acessíveis.":
      "When on, regular users get a maintenance notice; you (the owner), login, terms, privacy and webhooks remain accessible.",
    "Ligar manutenção para todos os usuários comuns?":
      "Turn on maintenance for all regular users?",
    "Modelos de IA do chat": "Chat AI models", "Modelos do chat": "Chat models",
    "Estado real vindo de /models ou /capabilities. Modelo pendente não é oferecido como disponível ao usuário. Região e preço interno só aparecem quando a API informa — sem estimativa inventada.":
      "Real status from /models or /capabilities. A pending model isn't offered as available to the user. Region and internal price only appear when the API reports them — no invented estimates.",
    "Preço interno": "Internal price", "Região": "Region",
    "só com preço da API": "only with API pricing",
    "A validação do provedor é feita pelo proprietário.":
      "Provider validation is done by the owner.",
    "Provedor base (Azure OpenAI)": "Base provider (Azure OpenAI)",
    "Provedor de e-mail transacional": "Transactional email provider",
    "Preço BRL/mês": "Price BRL/mo", "Preço USD/mês": "Price USD/mo",
    "Salvar preço/cotas deste plano no backend?":
      "Save this plan's price/quotas to the backend?",
    "Troca manual de plano fica registrada como ajuste do administrador — não finge pagamento. Plano pago de cliente só libera com pagamento confirmado.":
      "A manual plan change is recorded as an admin adjustment — it doesn't fake a payment. A customer's paid plan only unlocks with confirmed payment.",
    "Trocar manualmente o plano deste usuário? Fica registrado no painel.":
      "Manually change this user's plan? It will be recorded in the panel.",
    "Bloquear esta conta e encerrar as sessões?": "Block this account and end its sessions?",
    "Desbloquear esta conta?": "Unblock this account?",
    "Gerar link pessoal de redefinição para este usuário?":
      "Generate a personal reset link for this user?",
    "Link de senha": "Password link",
    "Reembolsar cota": "Refund quota",
    "Reembolsar 1 cota deste job com falha?": "Refund 1 quota for this failed job?",
    "Reconciliar pendentes agora": "Reconcile pending now",
    "Buscar nome ou e-mail…": "Search name or email…",
    "Buscar projeto, conversa, job ou e-mail…": "Search project, conversation, job or email…",
    "Prospecção Mautic (somente opt-in)": "Mautic prospecting (opt-in only)",
    "Métricas Mautic indisponíveis.": "Mautic metrics unavailable.",
    "abrir painel Mautic Astra": "open Astra Mautic panel",
    "Opt-ins no cadastro:": "Sign-up opt-ins:",
    "Registro administrativo": "Admin record",
    "Configurar MFA (OWNER)": "Configure MFA (OWNER)",
    "IA local": "Local AI", "Cadastrar endpoint": "Register endpoint",
    "Endereço base": "Base URL", "Modelo padrão": "Default model",
    "Validar conexão": "Validate connection", "Excluir conexão": "Delete connection",
    "Nenhum endpoint local cadastrado.": "No local endpoint registered.",
    "Conecte um servidor de IA seu (Ollama/LM Studio, API compatível). A chave, se houver, vai só na requisição e nunca é guardada.":
      "Connect your own AI server (Ollama/LM Studio, compatible API). The key, if any, only goes in the request and is never stored.",
    "Conversar com o endpoint ativo": "Chat with the active endpoint",
    "Pergunte algo ao seu modelo local…": "Ask your local model something…",
    "Enviar ao modelo local": "Send to local model",
    "Essa conexão já existe.": "That connection already exists.",
    /* ---- voz / câmera ---- */
    "Pandora Astra · Modo de voz": "Pandora Astra · Voice mode",
    "Modo de voz da Pandora Astra": "Pandora Astra voice mode",
    "Fechar modo de voz": "Close voice mode", "Fechar câmera": "Close camera",
    "Falar": "Speak", "⌨ Digitar": "⌨ Type", "■ Interromper": "■ Interrupt",
    "Continuar ouvindo após a resposta": "Keep listening after the response",
    "Toque no orbe para falar de novo": "Tap the orb to speak again",
    "Interrompido. Toque no orbe para falar": "Interrupted. Tap the orb to speak",
    "e toque no orbe para tentar de novo.": "and tap the orb to try again.",
    "Leia na legenda ou na conversa.": "Read it in the caption or in the conversation.",
    "Falando o começo da resposta — o texto completo está na conversa":
      "Speaking the start of the response — the full text is in the conversation",
    "A resposta chegou, mas a voz não funcionou:":
      "The response arrived, but the voice didn't work:",
    "Não foi possível tocar a voz. A resposta está na legenda e na conversa.":
      "Couldn't play the voice. The response is in the caption and in the conversation.",
    "A IA não respondeu desta vez — veja o aviso na conversa":
      "The AI didn't respond this time — see the notice in the conversation",
    "Modo de voz fechado — a resposta continua na conversa.":
      "Voice mode closed — the response continues in the conversation.",
    "Microfone e câmera só ligam com a sua permissão. Sua voz é transcrita no servidor (Whisper local) e a resposta é falada pela voz da Pandora — transcrição, mensagem e voz contam na cota do seu plano.":
      "Microphone and camera only turn on with your permission. Your voice is transcribed on the server (local Whisper) and the response is spoken in Pandora's voice — transcription, message and voice count toward your plan quota.",
    "Microfone bloqueado: permita o acesso ao microfone nas configurações do navegador para usar o modo de voz.":
      "Microphone blocked: allow microphone access in your browser settings to use voice mode.",
    "Nenhum microfone encontrado neste aparelho.": "No microphone found on this device.",
    "Não foi possível iniciar a gravação neste navegador.":
      "Couldn't start recording in this browser.",
    "Limite de 2 minutos de gravação atingido — enviando o que foi falado.":
      "2-minute recording limit reached — sending what was spoken.",
    "Ditado não suportado neste navegador": "Dictation not supported in this browser",
    "Ditado por voz não é suportado neste navegador. Use o teclado ou anexe um áudio.":
      "Voice dictation isn't supported in this browser. Use the keyboard or attach an audio file.",
    "Pedindo permissão da câmera…": "Asking for camera permission…",
    "A câmera só liga com a sua permissão e desliga ao fechar. Nada é gravado: a foto só entra na conversa quando você toca em “Tirar foto”.":
      "The camera only turns on with your permission and turns off when you close it. Nothing is recorded: the photo only enters the conversation when you tap “Take photo”.",
    "Tirar foto": "Take photo", "🔄 Virar": "🔄 Flip",
    "Enviar do aparelho": "Send from device",
    "Câmera bloqueada: permita o acesso à câmera nas configurações do navegador, ou envie uma foto do aparelho.":
      "Camera blocked: allow camera access in your browser settings, or send a photo from your device.",
    "Nenhuma câmera encontrada neste aparelho. Envie uma foto do aparelho.":
      "No camera found on this device. Send a photo from your device.",
    "Câmera não suportada neste navegador. Use o botão Anexar.":
      "Camera not supported in this browser. Use the Attach button.",
    "Não foi possível capturar a foto. Tente de novo.":
      "Couldn't capture the photo. Try again.",
    "Não foi possível anexar a foto nesta tela. Use o botão Anexar.":
      "Couldn't attach the photo on this screen. Use the Attach button.",
    "Foto anexada à conversa. Escreva sua mensagem e envie.":
      "Photo attached to the conversation. Write your message and send it.",
    "Falha ao anexar a foto:": "Failed to attach the photo:",
    "está em uso por outro aplicativo. Feche-o e tente de novo.":
      "is in use by another app. Close it and try again.",
    /* ---- erros / avisos / modelo ---- */
    "Não foi possível carregar esta tela:": "Couldn't load this screen:",
    "Não foi possível carregar as conversas:": "Couldn't load the conversations:",
    "Não foi possível carregar o histórico:": "Couldn't load the history:",
    "Histórico indisponível neste servidor.": "History unavailable on this server.",
    "Anexos ainda indisponíveis neste servidor.": "Attachments still unavailable on this server.",
    "Restauração de versão indisponível neste servidor.":
      "Version restore unavailable on this server.",
    "O servidor ainda não suporta esta ação nesta conversa.":
      "The server doesn't support this action in this conversation yet.",
    "Aceite os Termos de Uso e a Política de Privacidade para criar a conta.":
      "Accept the Terms of Use and Privacy Policy to create the account.",
    "Conta bloqueada. Fale com o suporte: usaesuporte@gmail.com.":
      "Account blocked. Contact support: usaesuporte@gmail.com.",
    "Esta conta tem MFA ativo: entre com e-mail, senha e o código do autenticador.":
      "This account has MFA enabled: sign in with email, password and the authenticator code.",
    "Login com Google cancelado.": "Google sign-in canceled.",
    "A tentativa de login com Google expirou. Tente de novo.":
      "The Google sign-in attempt expired. Try again.",
    "O Google não confirmou um e-mail verificado para esta conta.":
      "Google didn't confirm a verified email for this account.",
    "Não foi possível concluir o login com Google. Tente de novo ou entre com e-mail e senha.":
      "Couldn't complete Google sign-in. Try again or sign in with email and password.",
    "Login com Google ainda não foi ativado pelo administrador. Entre com e-mail e senha por enquanto.":
      "Google sign-in hasn't been enabled by the administrator yet. Sign in with email and password for now.",
    "Serviço desconhecido:": "Unknown service:",
    "continua em segundo plano e o resultado aparece aqui depois.":
      "continues in the background and the result shows up here later.",
    "No chat há um seletor de modelo:": "In chat there's a model selector:",
    "(Microsoft Azure) é o modelo base;": "(Microsoft Azure) is the base model;",
    "Modelo pendente aparece no seletor desabilitado, sem promessa de disponibilidade, até a ativação ser confirmada pela API.":
      "A pending model appears disabled in the selector, with no promise of availability, until activation is confirmed by the API.",
    "Suas mensagens ficam salvas; as respostas passam a funcionar quando o provedor Azure OpenAI for configurado no servidor.":
      "Your messages are saved; responses start working once the Azure OpenAI provider is configured on the server.",
    "O chat salva suas mensagens, mas as respostas só funcionam após configurar o provedor Azure OpenAI no servidor (veja Configurações).":
      "Chat saves your messages, but responses only work after configuring the Azure OpenAI provider on the server (see Settings).",
    "Gerando com a Pandora Astra": "Generating with Pandora Astra",
    "Editar esta mensagem remove as mensagens seguintes desta conversa":
      "Editing this message removes the following messages in this conversation",
    "Salvar e reenviar": "Save and resend",
    "Buscar comandos, projetos e conversas": "Search commands, projects and conversations",
    "Buscar comandos, projetos e conversas… ( / para slash )":
      "Search commands, projects and conversations… ( / for slash )",
    "↑↓ navegar · Enter executar · Esc fechar · Ctrl+K alternar":
      "↑↓ navigate · Enter run · Esc close · Ctrl+K toggle",
    "Explore os Estúdios (imagem, vídeo, voz, 3D, Flow) e o atalho Ctrl+K.":
      "Explore the Studios (image, video, voice, 3D, Flow) and the Ctrl+K shortcut.",
    /* ---- GameVerse ---- */
    "Sua gameplay vira reportagem. Sua selfie vira lenda. Seu DNA gamer vira arte.":
      "Your gameplay becomes a news report. Your selfie becomes legend. Your gamer DNA becomes art.",
    "Criado por David Ferreira Magalhães · Conteúdo fictício gerado por IA · Sem afiliação com Rockstar Games ou qualquer franquia.":
      "Created by David Ferreira Magalhães · Fictional AI-generated content · No affiliation with Rockstar Games or any franchise.",
    "🔴 GameVerse AO VIVO": "🔴 GameVerse LIVE",
    "Compartilhe sua tela e a IA comenta/narra sua gameplay em tempo real, detecta os melhores momentos e salva clipes para a reportagem. Você escolhe a tela, vê o indicador AO VIVO e para quando quiser — nada é gravado sem você mandar. Não modificamos jogo, arquivos nem servidores de terceiros: só interpretamos a tela compartilhada.":
      "Share your screen and the AI comments on/narrates your gameplay in real time, detects the best moments and saves clips for the report. You choose the screen, see the LIVE indicator and stop whenever you want — nothing is recorded without your command. We don't modify games, files or third-party servers: we only interpret the shared screen.",
    "Breaking News ao vivo": "Live Breaking News",
    "Narrador esportivo": "Sports narrator", "Copilot gamer": "Gamer copilot",
    "Jornal TV": "TV News", "Policial": "Police", "Esportivo": "Sports",
    "Cinematográfico": "Cinematic", "Humor": "Comedy",
    "Consinto compartilhar minha tela para comentários ao vivo":
      "I consent to share my screen for live commentary",
    "🔴 Compartilhar tela e começar": "🔴 Share screen and start",
    "⏹ Parar agora": "⏹ Stop now", "⭐ Salvar clipe do momento": "⭐ Save clip of the moment",
    "● AO VIVO — sua tela está sendo interpretada pela IA":
      "● LIVE — your screen is being interpreted by the AI",
    "Visitante: demo 2 min. Conta: bloco de 5 min = 4 créditos gamer, mesma qualidade em todos os planos.":
      "Guest: 2-min demo. Account: 5-min block = 4 gamer credits, same quality on every plan.",
    "Upload da gameplay → roteiro GPT-6.3, narração neural, vinheta, manchetes, legendas, replay zoom, trilha IA, vídeos 9:16 + 16:9.":
      "Gameplay upload → GPT-6.3 script, neural narration, intro, headlines, captions, replay zoom, AI soundtrack, 9:16 + 16:9 videos.",
    "Descreva o momento épico da gameplay": "Describe the epic gameplay moment",
    "Tenho direitos sobre esta gameplay": "I have rights to this gameplay",
    "Gerar reportagem": "Generate report",
    "Selfie com consentimento → cartaz de procurado fictício cinematográfico, ficha, recompensa e desafio compartilhável. Visitante: 1 demo grátis.":
      "Selfie with consent → fictional cinematic wanted poster, record sheet, reward and shareable challenge. Guest: 1 free demo.",
    "Codinome fictício": "Fictional codename",
    "Crime fictício engraçado": "Funny fictional crime",
    "Recompensa fictícia": "Fictional reward",
    "Desafio para amigos": "Challenge for friends",
    "Consinto usar minha selfie nesta arte fictícia":
      "I consent to use my selfie in this fictional artwork",
    "Tenho direitos sobre a imagem": "I have rights to the image",
    "Criar cartaz · 5 créditos": "Create poster · 5 credits",
    "Seu perfil de jogador em card premium compartilhável.":
      "Your player profile in a premium shareable card.",
    "Seu nome gamer": "Your gamer name", "Reflexo": "Reflex",
    "Estratégia": "Strategy", "Exploração": "Exploration",
    "Competitividade": "Competitiveness", "Criatividade": "Creativity",
    "Equipe": "Teamwork", "Gerar DNA · 3 créditos": "Generate DNA · 3 credits",
    "💎 Créditos gamer": "💎 Gamer credits",
    "Pagamento real e seguro: no Brasil via Mercado Pago (Pix/cartão), em inglês via Stripe (dólar). O crédito só libera após o pagamento ser confirmado pela API do provedor — voltar para esta página não libera sozinho. Reembolso ou chargeback remove os créditos do pacote. Créditos avulsos não expiram no mês. Arquivos expiram em 30 dias e podem ser excluídos.":
      "Real, secure payment: in Brazil via Mercado Pago (Pix/card), in English via Stripe (US dollars). Credit only unlocks after the provider API confirms payment — returning to this page does not unlock it by itself. A refund or chargeback removes the pack credits. One-off credits do not expire at month end. Files expire in 30 days and can be deleted.",
    "Comprar": "Buy",
    "Visitante: 1 demo grátis, mesma qualidade": "Guest: 1 free demo, same quality",
    "Gerando cartaz...": "Generating poster...", "Gerando cartaz com a IA…": "Generating poster with AI…",
    "Baixar cartaz": "Download poster", "Baixar DNA": "Download DNA",
    "Enviando gameplay...": "Sending gameplay...",
    "Baixar 9:16": "Download 9:16", "Baixar 16:9": "Download 16:9",
    "baixar clipe": "download clip", "Clipe na sua conta:": "Clip in your account:",
    "Momento salvo por você": "Moment saved by you",
    "Confirme o consentimento para compartilhar a tela.":
      "Confirm your consent to share the screen.",
    "Seu navegador não suporta compartilhar tela.": "Your browser doesn't support screen sharing.",
    "🔴 Ao vivo! A IA vai comentar a cada poucos segundos.":
      "🔴 Live! The AI will comment every few seconds.",
    "Escolha o arquivo ou informe o link.": "Choose the file or provide the link.",
    "Vídeo-ensaio pronto": "Video essay ready", "Baixar vídeo-ensaio": "Download video essay",
    "Relatório de cortes": "Cut report",
    /* ---- baixar / offline ---- */
    "Baixe o Pandora Astra para Windows: instalador oficial com tamanho e SHA-256 para conferência.":
      "Download Pandora Astra for Windows: official installer with size and SHA-256 to verify.",
    "Baixar para Windows — Pandora Astra": "Download for Windows — Pandora Astra",
    "Pandora Astra para Windows": "Pandora Astra for Windows",
    "Aplicativo desktop do Pandora Astra: instala por usuário (sem administrador), abre em janela própria e guarda seus dados em":
      "Pandora Astra desktop app: installs per user (no administrator), opens in its own window and stores your data in",
    "— desinstalar não apaga projetos.": "— uninstalling doesn't delete projects.",
    "Verificando o instalador publicado…": "Checking the published installer…",
    "Como instalar": "How to install",
    "Baixe o arquivo e confira o SHA-256 (no PowerShell:":
      "Download the file and verify the SHA-256 (in PowerShell:",
    "Execute o instalador (ou, no pacote ZIP, extraia e rode":
      "Run the installer (or, in the ZIP package, extract and run",
    "Abra “Pandora Astra” pelo Menu Iniciar. Fechar a janela do aplicativo encerra o servidor local.":
      "Open “Pandora Astra” from the Start Menu. Closing the app window shuts down the local server.",
    "O instalador ainda não tem assinatura de código, então o Windows SmartScreen pode mostrar um aviso na primeira abertura (“Mais informações” → “Executar assim mesmo”) — por isso o SHA-256 acima: só execute se o hash conferir. Sem provedor de IA configurado no seu computador, a IA aparece como “não configurada”; a versão web completa continua em":
      "The installer doesn't have a code signature yet, so Windows SmartScreen may show a warning on first launch (“More info” → “Run anyway”) — that's what the SHA-256 above is for: only run it if the hash matches. With no AI provider configured on your computer, the AI shows as “not configured”; the full web version remains at",
    "Instalador ainda não publicado.": "Installer not published yet.",
    "Não foi possível verificar o instalador agora. Tente recarregar a página.":
      "Couldn't check the installer right now. Try reloading the page.",
    "Pandora Astra — sem conexão": "Pandora Astra — offline",
    "Você está sem conexão": "You're offline",
    "O Pandora Astra precisa de internet para carregar seus projetos e conversas — nenhum dado seu fica guardado neste aparelho. Verifique a conexão e tente de novo.":
      "Pandora Astra needs internet to load your projects and conversations — none of your data is stored on this device. Check your connection and try again.",
    /* ---- jurídico: privacidade ---- */
    "1. Quem trata seus dados": "1. Who processes your data",
    "2. Dados que coletamos": "2. Data we collect",
    "3. Para que usamos": "3. What we use it for",
    "4. Bases legais (LGPD)": "4. Legal bases (LGPD)",
    "5. Compartilhamento e subprocessadores": "5. Sharing and subprocessors",
    "6. Seus direitos": "6. Your rights",
    "7. Retenção e exclusão": "7. Retention and deletion",
    "8. Segurança": "8. Security",
    "9. Crianças e adolescentes": "9. Children and adolescents",
    "10. Cookies e armazenamento local": "10. Cookies and local storage",
    "11. Alterações": "11. Changes",
    "O Pandora Astra foi criado por David Ferreira Magalhães e é operado por David Ferreira Magalhães, que atua como controlador dos dados pessoais tratados na plataforma para as finalidades desta política. O canal oficial para privacidade, suporte e exercício de direitos é":
      "Pandora Astra was created by David Ferreira Magalhães and is operated by David Ferreira Magalhães, who acts as controller of the personal data processed on the platform for the purposes of this policy. The official channel for privacy, support and exercising your rights is",
    "Cadastro:": "Sign-up:",
    "nome, e-mail, senha protegida por hash, plano, aceite dos termos e data de criação.":
      "name, email, hashed password, plan, terms acceptance and creation date.",
    "Uso:": "Usage:",
    "conversas, prompts, projetos, arquivos, anexos, artefatos, memórias que você salvar, jobs, registros de consumo/cotas/tokens e o modelo de IA escolhido e o que efetivamente respondeu (com provedor), para operar o seletor de modelos, aplicar cotas e auditar custos internos.":
      "conversations, prompts, projects, files, attachments, artifacts, memories you save, jobs, usage/quota/token records and the AI model chosen and the one that actually responded (with provider), to operate the model selector, apply quotas and audit internal costs.",
    "Pagamento:": "Payment:",
    "plano, provedor (Mercado Pago ou Stripe), status da assinatura e identificadores da transação. Não armazenamos número completo de cartão; o pagamento ocorre no ambiente do provedor.":
      "plan, provider (Mercado Pago or Stripe), subscription status and transaction identifiers. We don't store full card numbers; payment happens in the provider's environment.",
    "Técnicos e segurança:": "Technical and security:",
    "sessões, registros de acesso e eventos necessários para operar, prevenir abuso e investigar falhas.":
      "sessions, access logs and events needed to operate, prevent abuse and investigate failures.",
    "Modo visitante:": "Guest mode:",
    "mensagens do teste sem cadastro, cookie de sessão temporária e hashes de IP/dispositivo usados só para aplicar o limite de mensagens e prevenir abuso; contador de visitas agregado (página, dia e tipo humano/bot/desconhecido) com hash de salt rotativo diário, sem guardar IP nem navegador em texto puro; ao cadastrar ou entrar, a conversa pode migrar para a sua conta.":
      "trial messages without sign-up, temporary session cookie and IP/device hashes used only to apply the message limit and prevent abuse; aggregated visit counter (page, day and human/bot/unknown type) with a daily rotating-salt hash, without storing IP or browser in plain text; when you sign up or sign in, the conversation may migrate to your account.",
    "Para criar e proteger sua conta, entregar os serviços de IA e criação, aplicar cotas do plano, processar assinaturas, prestar suporte, prevenir fraude/abuso, cumprir obrigações legais e melhorar a plataforma com métricas agregadas.":
      "To create and protect your account, deliver the AI and creation services, apply plan quotas, process subscriptions, provide support, prevent fraud/abuse, comply with legal obligations and improve the platform with aggregated metrics.",
    "Tratamos dados principalmente para executar o contrato com você, cumprir obrigação legal/regulatória, exercer direitos em processos e, quando aplicável, por legítimo interesse em segurança e melhoria do serviço, sempre com proporcionalidade. Quando o consentimento for a base, você pode revogá-lo pelo suporte, sem afetar tratamentos anteriores lícitos.":
      "We process data mainly to perform the contract with you, comply with legal/regulatory obligations, exercise rights in legal proceedings and, where applicable, for legitimate interest in security and service improvement, always proportionately. When consent is the basis, you may revoke it through support, without affecting prior lawful processing.",
    "Compartilhamos apenas o necessário com subprocessadores que viabilizam o serviço:":
      "We share only what is necessary with subprocessors that make the service possible:",
    "— infraestrutura em nuvem e serviço dos modelos do chat (Azure OpenAI/Azure AI Foundry): modelo base GPT-6.3 Astra e, quando ativos, Grok 4.7 e Claude Opus 5.6 servidos pela Azure.":
      "— cloud infrastructure and chat model service (Azure OpenAI/Azure AI Foundry): base model GPT-6.3 Astra and, when active, Grok 4.7 and Claude Opus 5.6 served by Azure.",
    "— criadora do modelo Grok 4.7; envolvida apenas quando esse modelo estiver ativo na plataforma e for selecionado, nos termos do serviço Azure que o disponibiliza.":
      "— creator of the Grok 4.7 model; involved only when that model is active on the platform and selected, under the terms of the Azure service that provides it.",
    "— criadora do modelo Claude Opus 5.6; envolvida apenas quando esse modelo estiver ativo na plataforma e for selecionado, nos termos do serviço Azure que o disponibiliza.":
      "— creator of the Claude Opus 5.6 model; involved only when that model is active on the platform and selected, under the terms of the Azure service that provides it.",
    "— processamento de pagamentos e assinaturas.": "— payment and subscription processing.",
    "— envio de mensagens da conta e de suporte.": "— sending account and support messages.",
    "Em regra, seu prompt é enviado apenas ao serviço do modelo ativo selecionado; ferramentas de direção e geração podem usar o modelo base, e a resposta indica o modelo que respondeu quando a plataforma fornece essa informação. Modelo marcado no seletor como \"ativação pendente\" ou \"indisponível\" não recebe seus prompts enquanto não estiver ativo. Prompts, arquivos e contexto necessário podem ser processados por esses subprocessadores para gerar a resposta solicitada, prevenir abuso e cumprir obrigações legais, conforme os contratos e políticas de cada provedor.":
      "As a rule, your prompt is sent only to the selected active model's service; direction and generation tools may use the base model, and the response indicates which model responded when the platform provides that information. A model marked in the selector as \"activation pending\" or \"unavailable\" doesn't receive your prompts while it isn't active. Prompts, files and necessary context may be processed by these subprocessors to generate the requested response, prevent abuse and comply with legal obligations, under each provider's contracts and policies.",
    "Regiões e transferência internacional:": "Regions and international transfer:",
    "o processamento pode ocorrer fora do Brasil, na região Azure do recurso configurado para cada modelo. Quando a plataforma souber a região, ela pode ser exibida no seletor ou no painel administrativo; não prometemos uma região específica além da exibida. A transferência internacional observa as hipóteses da LGPD (art. 33), como execução do contrato com você e garantias contratuais dos provedores. Não vendemos dados pessoais.":
      "processing may occur outside Brazil, in the Azure region of the resource configured for each model. When the platform knows the region, it may be shown in the selector or admin panel; we don't promise a specific region beyond the one shown. International transfer follows the LGPD hypotheses (art. 33), such as performing the contract with you and providers' contractual safeguards. We don't sell personal data.",
    "Nos termos da LGPD (art. 18), você pode pedir gratuitamente confirmação do tratamento, acesso, correção, anonimização, bloqueio ou eliminação de dados desnecessários, excessivos ou em desconformidade, portabilidade quando aplicável, eliminação de dados tratados com consentimento, informação sobre compartilhamentos e sobre não consentir, revogação do consentimento, oposição e revisão de decisões unicamente automatizadas que afetem seus interesses, além de peticionar à ANPD e a órgãos de defesa do consumidor. Envie o pedido para":
      "Under the LGPD (art. 18), you may request, free of charge, confirmation of processing, access, correction, anonymization, blocking or deletion of unnecessary, excessive or non-compliant data, portability where applicable, deletion of data processed with consent, information about sharing and about not consenting, revocation of consent, objection and review of solely automated decisions affecting your interests, and you may petition the ANPD and consumer protection bodies. Send your request to",
    "ou pelo canal Reclamações e Sugestões; confirmação/acesso em formato simplificado é imediato ou, em declaração completa, em até 15 dias. Podemos pedir confirmação de identidade para proteger sua conta.":
      "or through the Complaints & Suggestions channel; simplified confirmation/access is immediate or, in a full statement, within 15 days. We may ask for identity confirmation to protect your account.",
    "Mantemos dados enquanto sua conta estiver ativa e pelo prazo necessário a obrigações legais, fiscais, de segurança e defesa de direitos. Registros de acesso a aplicações podem ser guardados sob sigilo por 6 meses quando exigido pelo Marco Civil da Internet. Mensagens de reclamações/sugestões são mantidas pelo tempo necessário ao atendimento e à defesa de direitos. Você pode excluir projetos, arquivos, conversas e memórias na plataforma e solicitar exclusão da conta pelo suporte, observadas retenções obrigatórias. Não envie dados sensíveis ou de terceiros em prompts, arquivos ou mensagens sem necessidade e base legal.":
      "We keep data while your account is active and for as long as needed for legal, tax, security and rights-defense obligations. Application access logs may be kept confidentially for 6 months when required by Brazil's Marco Civil da Internet. Complaint/suggestion messages are kept for as long as needed for support and rights defense. You can delete projects, files, conversations and memories on the platform and request account deletion through support, subject to mandatory retention. Don't send sensitive or third-party data in prompts, files or messages without necessity and a legal basis.",
    "Usamos senhas com hash forte, sessões protegidas, controle de acesso por usuário, registros administrativos e HTTPS. Nenhum sistema é absolutamente invulnerável; em incidente relevante, adotaremos as medidas e comunicações exigidas pela LGPD.":
      "We use strongly hashed passwords, protected sessions, per-user access control, admin records and HTTPS. No system is absolutely invulnerable; in a relevant incident, we will adopt the measures and communications required by the LGPD.",
    "O serviço é destinado a pessoas capazes de contratar. O tratamento de dados de crianças e adolescentes, quando houver, observará o melhor interesse e as exigências da LGPD e do Estatuto da Criança e do Adolescente.":
      "The service is intended for people legally able to contract. Processing of children's and adolescents' data, where it occurs, will observe their best interest and the requirements of the LGPD and the Child and Adolescent Statute.",
    "Usamos cookie de sessão para manter você conectado e armazenamento local para preferências como tema, modo de chat e modelo de IA escolhido no seletor. Não usamos esses recursos para vender publicidade comportamental.":
      "We use a session cookie to keep you signed in and local storage for preferences such as theme, chat mode and the AI model chosen in the selector. We don't use these to sell behavioral advertising.",
    "Podemos atualizar esta política. Mudanças relevantes serão avisadas na plataforma ou por e-mail, com nova data de vigência.":
      "We may update this policy. Relevant changes will be announced on the platform or by email, with a new effective date.",
    /* ---- jurídico: termos ---- */
    "1. O que é o Pandora Astra": "1. What Pandora Astra is",
    "2. Cadastro e conta": "2. Sign-up and account",
    "3. Modo visitante e plano Free de teste": "3. Guest mode and Free trial plan",
    "4. Planos pagos e cotas": "4. Paid plans and quotas",
    "5. Pagamento, renovação e cancelamento": "5. Payment, renewal and cancellation",
    "6. Arrependimento e reembolso": "6. Withdrawal and refunds",
    "7. Uso aceitável": "7. Acceptable use",
    "8. Conteúdo gerado por IA": "8. AI-generated content",
    "9. Seus projetos e propriedade intelectual": "9. Your projects and intellectual property",
    "10. Privacidade": "10. Privacy",
    "11. Disponibilidade e limites": "11. Availability and limits",
    "12. Suspensão e encerramento": "12. Suspension and termination",
    "13. Alterações destes termos": "13. Changes to these terms",
    "14. Lei aplicável e foro": "14. Applicable law and jurisdiction",
    "15. Contato": "15. Contact",
    "O Pandora Astra é uma plataforma de inteligência artificial criada por David Ferreira Magalhães, para conversar, programar, criar sites, projetos, documentos, jogos 2D e 3D, artefatos e automações, conforme os recursos efetivamente disponíveis e as cotas do seu plano. Recursos indisponíveis no servidor são marcados como indisponíveis, com o motivo, e não fazem parte da oferta enquanto não estiverem ativos.":
      "Pandora Astra is an artificial intelligence platform created by David Ferreira Magalhães, for chatting, coding, creating websites, projects, documents, 2D and 3D games, artifacts and automations, according to the features actually available and your plan quotas. Features unavailable on the server are marked as unavailable, with the reason, and aren't part of the offer while they aren't active.",
    "No chat há um seletor de modelo:": "In chat there's a model selector:",
    "(xAI via Microsoft Azure) e": "(xAI via Microsoft Azure) and",
    "(Anthropic via Microsoft Azure) só fazem parte da oferta quando o seletor os mostrar como ativos. Modelo marcado como \"ativação pendente\" ou \"indisponível\" não está disponível, não gera direito de uso e não tem data de ativação prometida. Se o modelo escolhido ficar indisponível, a plataforma pode responder com o modelo base ou recusar a geração com aviso; a resposta indica o modelo que efetivamente respondeu quando essa informação é fornecida. Sua escolha fica salva no navegador e passa a valer quando o modelo for ativado.":
      "(Anthropic via Microsoft Azure) are only part of the offer when the selector shows them as active. A model marked as \"activation pending\" or \"unavailable\" isn't available, creates no right of use and has no promised activation date. If the chosen model becomes unavailable, the platform may respond with the base model or refuse the generation with a notice; the response indicates which model actually responded when that information is provided. Your choice is saved in the browser and takes effect when the model is activated.",
    "Você deve fornecer dados verdadeiros, manter sua senha em sigilo e responder pelas atividades da sua conta. Avise imediatamente o suporte se suspeitar de acesso não autorizado. Contas podem ser bloqueadas em caso de fraude, abuso, risco de segurança ou descumprimento destes termos, com registro administrativo.":
      "You must provide truthful data, keep your password secret and be responsible for your account's activities. Notify support immediately if you suspect unauthorized access. Accounts may be blocked in case of fraud, abuse, security risk or breach of these terms, with an admin record.",
    "Sem cadastro, o modo visitante é uma amostra do potencial: qualidade real dos modelos ativos do seletor (inclusive modos Pro, Ultra e Auto) com limite de quantidade — atualmente 5 mensagens no total por sessão, sem projetos, arquivos, downloads ou painel administrativo. Ao atingir o limite, é necessário criar conta para continuar; a conversa de visitante pode ser migrada para a conta criada ou acessada. Tentativas de burlar o limite podem ser bloqueadas por controles anti-abuso.":
      "Without sign-up, guest mode is a sample of the potential: real quality from the selector's active models (including Pro, Ultra and Auto modes) with a quantity limit — currently 5 messages total per session, with no projects, files, downloads or admin panel. Upon reaching the limit, you need to create an account to continue; the guest conversation may migrate to the created or accessed account. Attempts to bypass the limit may be blocked by anti-abuse controls.",
    "O plano Free é gratuito e é a amostra do potencial da máquina e das ferramentas: a qualidade não é degradada (mesmos modelos ativos do seletor, mesmos motores e mesmos parâmetros de qualidade dos planos pagos); os limites são de quantidade — atualmente 5 mensagens de IA por dia (das quais até 2 em modos avançados Pro/Ultra/Auto), 1 projeto, 20 MB de armazenamento, 5 imagens, 1 vídeo, 3 vozes, 2 transcrições e 1 música por dia. Gerações de programação, site, documento, jogo e automação contam na cota diária. Para produzir em volume, é necessário assinar um plano pago, liberado somente após a confirmação do pagamento. Os limites vigentes são os exibidos na página de Planos e aplicados no servidor.":
      "The Free plan is free and is the sample of the machine's and tools' potential: quality isn't degraded (same active selector models, same engines and same quality parameters as paid plans); the limits are quantity — currently 5 AI messages per day (of which up to 2 in advanced Pro/Ultra/Auto modes), 1 project, 20 MB of storage, 5 images, 1 video, 3 voices, 2 transcriptions and 1 song per day. Coding, website, document, game and automation generations count toward the daily quota. To produce at volume, you need a paid plan, unlocked only after payment confirmation. The current limits are those shown on the Plans page and enforced on the server.",
    "Starter, Creator, Pro, Ultra e Business são mensais e só são liberados após confirmação do pagamento pelo Mercado Pago ou Stripe. Todos os planos, incluindo visitante e Free, têm a mesma qualidade nos modelos ativos; o que muda é a quantidade (cotas). Custos e preços internos cobrados pelos provedores de modelo (Microsoft Azure, xAI e Anthropic) não alteram o preço do seu plano durante o período já contratado; o preço exibido antes da contratação é o preço do plano. Cada mensagem conta na cota do plano independentemente do modelo ativo escolhido, salvo regra diversa exibida na página de Planos antes da contratação. Clicar em assinar ou abrir o checkout não libera plano pago. Cada plano tem cotas diárias de IA/gerações, limite de projetos e armazenamento exibidos antes da contratação e aplicados no servidor. Ao atingir a cota, novas gerações podem ser recusadas até a renovação diária ou troca de plano.":
      "Starter, Creator, Pro, Ultra and Business are monthly and only unlock after payment confirmation by Mercado Pago or Stripe. All plans, including guest and Free, have the same quality on active models; what changes is quantity (quotas). Internal costs and prices charged by model providers (Microsoft Azure, xAI and Anthropic) don't change your plan price during the already-contracted period; the price shown before contracting is the plan price. Each message counts toward the plan quota regardless of the active model chosen, unless a different rule is shown on the Plans page before contracting. Clicking subscribe or opening checkout doesn't unlock a paid plan. Each plan has daily AI/generation quotas, project limits and storage shown before contracting and enforced on the server. Upon reaching the quota, new generations may be refused until the daily renewal or a plan change.",
    "Preços, moeda e forma de pagamento são mostrados antes da contratação. Assinaturas podem renovar automaticamente conforme a autorização dada no provedor de pagamento, até cancelamento. Você pode cancelar a renovação pelos canais do provedor ou pedindo ajuda em":
      "Prices, currency and payment method are shown before contracting. Subscriptions may renew automatically according to the authorization given at the payment provider, until canceled. You can cancel renewal through the provider's channels or by asking for help at",
    "; o cancelamento evita cobranças futuras e o acesso pago permanece até o fim do período já pago, salvo regra diversa informada na oferta ou exigência legal. Após o término, a conta volta ao Free, sem apagar automaticamente seus projetos.":
      "; cancellation prevents future charges and paid access remains until the end of the already-paid period, unless a different rule is stated in the offer or required by law. After it ends, the account returns to Free, without automatically deleting your projects.",
    "Na contratação fora do estabelecimento comercial, você pode desistir em 7 dias da assinatura ou do recebimento do serviço (CDC, art. 49), pelo canal Reclamações e Sugestões no app ou por":
      "For contracts made outside a commercial establishment, you may withdraw within 7 days of subscribing or receiving the service (CDC, art. 49), through the Complaints & Suggestions channel in the app or via",
    ", sem ônus. Exercido o arrependimento, rescindimos a assinatura e contratos acessórios, comunicamos imediatamente a instituição financeira/administradora para não lançamento ou estorno e devolvemos de imediato os valores pagos, monetariamente atualizados, com confirmação do recebimento do pedido. Fora das hipóteses legais ou de falha comprovada do serviço, valores de períodos já utilizados não são automaticamente reembolsáveis. Nada nestes termos reduz direitos garantidos ao consumidor.":
      ", at no cost. Upon withdrawal, we terminate the subscription and ancillary contracts, immediately notify the financial institution/administrator to prevent posting or to refund, and immediately return the amounts paid, monetarily adjusted, with confirmation of receipt of the request. Outside legal hypotheses or proven service failure, amounts for already-used periods aren't automatically refundable. Nothing in these terms reduces consumer-guaranteed rights.",
    "Reclamações, dúvidas, sugestões, pedidos de suspensão/cancelamento e denúncias de conteúdo podem ser feitos pelo canal":
      "Complaints, questions, suggestions, suspension/cancellation requests and content reports can be made through the",
    "no rodapé/ajuda do app ou por": "channel in the app footer/help or via",
    ". Você recebe protocolo; buscamos responder em até 5 dias, sem prejuízo de prazos legais menores.":
      ". You receive a protocol number; we aim to respond within 5 days, without prejudice to shorter legal deadlines.",
    "É proibido usar a plataforma para violar leis ou direitos de terceiros; gerar ou distribuir conteúdo ilícito, fraudulento, difamatório, discriminatório ou que explore menores; invadir sistemas; burlar cotas, pagamentos ou segurança; enviar spam/malware; coletar dados de terceiros sem base legal; ou sobrecarregar intencionalmente a infraestrutura. Podemos limitar, suspender ou encerrar contas abusivas, preservando registros quando necessário.":
      "It's forbidden to use the platform to violate laws or third-party rights; generate or distribute illicit, fraudulent, defamatory, discriminatory content or content exploiting minors; break into systems; bypass quotas, payments or security; send spam/malware; collect third-party data without a legal basis; or intentionally overload the infrastructure. We may limit, suspend or terminate abusive accounts, preserving records when necessary.",
    "Respostas e criações de IA podem conter erros, omissões ou material inadequado ao seu caso. Você deve revisar, testar e validar o resultado antes de publicar, vender, executar código ou tomar decisões jurídicas, médicas, financeiras ou de segurança. O Pandora Astra não substitui profissionais habilitados.":
      "AI responses and creations may contain errors, omissions or material unsuitable for your case. You must review, test and validate the result before publishing, selling, running code or making legal, medical, financial or safety decisions. Pandora Astra doesn't replace qualified professionals.",
    "Você mantém os direitos sobre o conteúdo que envia e, na medida permitida por lei, sobre os projetos e arquivos gerados para você na sua conta. Você nos concede apenas a licença necessária para armazenar, processar e exibir esse conteúdo para operar o serviço. Você é responsável por ter direitos sobre textos, imagens, códigos, marcas e dados que enviar ou publicar.":
      "You keep the rights to the content you send and, to the extent permitted by law, to the projects and files generated for you in your account. You grant us only the license needed to store, process and display that content to operate the service. You're responsible for having rights to texts, images, code, brands and data you send or publish.",
    "O tratamento de dados pessoais segue a": "Personal data processing follows the",
    "e a LGPD. Para exercer direitos ou tirar dúvidas, escreva para":
      "and the LGPD. To exercise rights or ask questions, write to",
    "Buscamos manter o serviço disponível e seguro, mas podem ocorrer manutenção, falhas ou limites dos provedores de modelo (Microsoft Azure, xAI e Anthropic), limites de capacidade e interrupções. A disponibilidade de um modelo de terceiro pode mudar por decisão ou falha do provedor; nesse caso o seletor passa a mostrar o estado real e o modelo base continua sendo a alternativa, sem prejuízo dos direitos do consumidor sobre o período já pago. Avisaremos manutenções programadas quando viável. Na extensão permitida por lei, não respondemos por perdas indiretas decorrentes de uso indevido, conteúdo não revisado ou indisponibilidade de terceiros, sem afastar responsabilidades legais por defeito do serviço.":
      "We strive to keep the service available and secure, but maintenance, failures or limits of model providers (Microsoft Azure, xAI and Anthropic), capacity limits and interruptions may occur. A third-party model's availability may change due to provider decisions or failures; in that case the selector shows the real status and the base model remains the alternative, without prejudice to consumer rights over the already-paid period. We'll announce scheduled maintenance when feasible. To the extent permitted by law, we aren't liable for indirect losses arising from misuse, unreviewed content or third-party unavailability, without waiving legal liability for service defects.",
    "Podemos suspender recursos ou contas para proteger usuários, cumprir ordem legal ou impedir abuso. Quando possível, informaremos o motivo e o canal de suporte. Você pode parar de usar e pedir exclusão da conta pelo suporte, observadas retenções legais.":
      "We may suspend features or accounts to protect users, comply with legal orders or prevent abuse. When possible, we'll inform you of the reason and the support channel. You can stop using it and request account deletion through support, subject to legal retention.",
    "Podemos atualizar estes termos para refletir recursos, preços futuros ou exigências legais. Mudanças relevantes serão avisadas na plataforma ou por e-mail antes de valerem para novas contratações/renovações, conforme a lei. Se não concordar, você pode cancelar e deixar de usar o serviço.":
      "We may update these terms to reflect features, future prices or legal requirements. Relevant changes will be announced on the platform or by email before taking effect for new contracts/renewals, as required by law. If you don't agree, you can cancel and stop using the service.",
    "Aplicam-se as leis brasileiras, incluindo CDC, LGPD e Marco Civil da Internet. Fica eleito o foro do domicílio do consumidor quando a lei assim determinar; nos demais casos, o foro competente conforme a legislação brasileira.":
      "Brazilian laws apply, including the CDC, LGPD and Marco Civil da Internet. The consumer's domicile forum is elected when the law so determines; otherwise, the competent forum under Brazilian legislation.",
    "Suporte e contato oficial:": "Support and official contact:",
    ". Dúvidas, reclamações, cancelamentos e pedidos relacionados a estes termos podem ser feitos por esse e-mail ou pelo canal Reclamações e Sugestões no app.":
      ". Questions, complaints, cancellations and requests related to these terms can be made via that email or the Complaints & Suggestions channel in the app.",
    /* ---- Estúdio 3D / Canvas ---- */
    "Pandora Astra — Estúdio 3D": "Pandora Astra — 3D Studio",
    "Pandora Astra — Estúdio 3D guiado: comece de um modelo pronto, envie seu arquivo GLB/GLTF/OBJ ou descreva a cena para a IA montar. Salve na sua conta e exporte GLTF/OBJ.":
      "Pandora Astra — guided 3D Studio: start from a ready-made model, upload your GLB/GLTF/OBJ file or describe the scene for the AI to build. Save to your account and export GLTF/OBJ.",
    "Carregando o Estúdio 3D…": "Loading the 3D Studio…",
    "Voltar para o Pandora Astra": "Back to Pandora Astra",
    "Arraste para orbitar · roda do mouse = zoom · botão direito = mover câmera · clique num objeto para selecionar":
      "Drag to orbit · mouse wheel = zoom · right button = move camera · click an object to select",
    "Como começar no Estúdio 3D": "How to start in the 3D Studio",
    "Comece do jeito que preferir — depois ajuste, ilumine e salve ou exporte. Sem saber modelar: escolha um caminho:":
      "Start however you prefer — then adjust, light and save or export. No modeling skills needed: pick a path:",
    "Três jeitos de começar: modelo pronto, seu arquivo 3D ou descrevendo para a IA. Você pode combinar os três na mesma cena.":
      "Three ways to start: ready-made model, your 3D file, or describing it to the AI. You can combine all three in the same scene.",
    "Fechar ajuda": "Close help", "Comece": "Start",
    "Crie sua cena 3D em 4 passos": "Create your 3D scene in 4 steps",
    "Passo a passo do Estúdio 3D": "3D Studio step by step",
    "1 · Usar um modelo pronto": "1 · Use a ready-made model",
    "2 · Enviar meu arquivo 3D (GLB, GLTF ou OBJ)": "2 · Upload my 3D file (GLB, GLTF or OBJ)",
    "3 · Descrever e a IA (GPT-6.3) monta": "3 · Describe it and the AI (GPT-6.3) builds it",
    "✦ Descreva a cena — a IA monta para você": "✦ Describe the scene — the AI builds it for you",
    "Monte a cena no navegador, salve na sua conta Pandora Astra e exporte em GLTF, GLB ou OBJ. Siga os passos — toque num passo para ir direto a ele.":
      "Build the scene in the browser, save it to your Pandora Astra account and export as GLTF, GLB or OBJ. Follow the steps — tap a step to jump straight to it.",
    "Modelos prontos — toque para usar": "Ready-made models — tap to use",
    "Cenas montadas prontas para editar": "Pre-built scenes ready to edit",
    "Arquivo 3D padrão, gerado no servidor": "Standard 3D file, generated on the server",
    "Arquivo 3D simples, gerado no servidor": "Simple 3D file, generated on the server",
    "Cena só com o chão, para montar do zero": "Scene with just the floor, to build from scratch",
    "Começar do zero (só o chão)": "Start from scratch (floor only)",
    "Envie seu arquivo 3D": "Upload your 3D file",
    "Clique aqui ou arraste e solte o arquivo sobre a cena.":
      "Click here or drag and drop the file onto the scene.",
    "Clique para escolher o arquivo, ou arraste e solte aqui ou sobre a cena":
      "Click to choose the file, or drag and drop here or onto the scene",
    "Solte o arquivo aqui para colocar na cena": "Drop the file here to place it in the scene",
    "O modelo importado aparece na cena na hora e pode ser movido e redimensionado no passo 2. Ele fica nesta sessão do navegador; para levá-lo junto, use “Exportar GLB (com importados)” no passo 4. Salvar na conta guarda os objetos do editor.":
      "The imported model appears in the scene right away and can be moved and resized in step 2. It stays in this browser session; to take it with you, use “Export GLB (with imports)” in step 4. Saving to your account stores the editor objects.",
    "Criar cena com IA": "Create scene with AI",
    "Chama o GPT-6.3 para montar a cena descrita": "Calls GPT-6.3 to build the described scene",
    "Escreva em português o que imagina; o GPT-6.3 monta a cena com objetos, cores e luzes. Depois é só ajustar. Usa 1 crédito da cota diária de IA do seu plano.":
      "Write what you imagine; GPT-6.3 builds the scene with objects, colors and lights. Then just adjust. Uses 1 credit from your plan's daily AI quota.",
    "Ex.: uma rua de cidade à noite com prédios neon, uma lua grande e carros coloridos":
      "E.g.: a city street at night with neon buildings, a big moon and colorful cars",
    "Monte e ajuste": "Build and adjust",
    "Adicione formas, clique num objeto na cena (ou na lista) e ajuste posição, tamanho e cor. Arraste na cena para girar a câmera.":
      "Add shapes, click an object in the scene (or in the list) and adjust position, size and color. Drag in the scene to rotate the camera.",
    "Formas básicas para montar qualquer cena": "Basic shapes to build any scene",
    "Adicionar objeto": "Add object", "Adicionar": "Add",
    "Objetos da cena": "Scene objects", "Objeto selecionado": "Selected object",
    "Modelo importado selecionado": "Imported model selected",
    "Nenhum objeto ainda — volte ao passo 1 ou adicione uma forma acima.":
      "No objects yet — go back to step 1 or add a shape above.",
    "Posição (x, y, z)": "Position (x, y, z)", "Escala (x, y, z)": "Scale (x, y, z)",
    "Rotação em graus (x, y, z)": "Rotation in degrees (x, y, z)",
    "Cor do material": "Material color", "Rugosidade": "Roughness",
    "Metalicidade": "Metalness", "Opacidade": "Opacity",
    "Aramado (wireframe)": "Wireframe",
    "0 = plástico/madeira, 1 = metal": "0 = plastic/wood, 1 = metal",
    "Excluir objeto": "Delete object", "Remover da cena": "Remove from scene",
    "Luz e clima": "Light and mood", "Luzes": "Lights",
    "A cor de fundo e as luzes mudam o clima da cena: ambiente ilumina tudo, direcional é o “sol”, pontual é uma lâmpada colorida num ponto.":
      "The background color and lights change the scene's mood: ambient lights everything, directional is the “sun”, point is a colored lamp at a point.",
    "Cor de fundo": "Background color",
    "+ Ambiente": "+ Ambient", "+ Direcional": "+ Directional", "+ Pontual": "+ Point",
    "Luz geral, sem direção": "General light, no direction",
    "Como o sol: ilumina de uma direção": "Like the sun: lights from one direction",
    "Lâmpada num ponto, boa para neon": "Lamp at a point, good for neon",
    "Salve e exporte": "Save and export",
    "Salve na sua conta para reabrir depois, exporte para usar em outros programas ou convide alguém para colaborar.":
      "Save to your account to reopen later, export to use in other programs, or invite someone to collaborate.",
    "Nome da cena": "Scene name", "Salvar na minha conta": "Save to my account",
    "Guarda a cena na sua conta Pandora Astra": "Stores the scene in your Pandora Astra account",
    "Minhas cenas salvas (e compartilhadas comigo)": "My saved scenes (and shared with me)",
    "— nenhuma cena salva —": "— no saved scenes —",
    "— entrar para listar —": "— sign in to list —",
    "Abrir cena selecionada": "Open selected scene", "Atualizar lista": "Refresh list",
    "Exportar": "Export", "Exportar GLTF": "Export GLTF", "Exportar OBJ": "Export OBJ",
    "Exportar GLB (com importados)": "Export GLB (with imports)",
    "Baixar JSON da cena": "Download scene JSON",
    "Colaboração": "Collaboration",
    "Convide por e-mail para o seu workspace: visualizador só lê/baixa; editor também edita cenas e faixas. A pessoa aceita entrando com o mesmo e-mail.":
      "Invite by email to your workspace: viewers only read/download; editors also edit scenes and tracks. The person accepts by signing in with the same email.",
    "E-mail do convidado": "Guest email", "pessoa@exemplo.com": "person@example.com",
    "Visualizador (só leitura)": "Viewer (read-only)", "Editor (lê e edita)": "Editor (reads and edits)",
    "Enviar convite": "Send invite", "Ver membros": "View members",
    "Cena vazia pronta. Adicione objetos no passo 2 ou envie um arquivo no passo 1.":
      "Empty scene ready. Add objects in step 2 or upload a file in step 1.",
    "Escritório moderno": "Modern office",
    "Prédios, lua e luzes coloridas": "Buildings, moon and colorful lights",
    "Árvores, lago, banco e sol baixo": "Trees, lake, bench and low sun",
    "Planeta com anel, luas e estrelas": "Planet with ring, moons and stars",
    "Pedestal de vitrine para foto e vídeo": "Showcase pedestal for photo and video",
    "Chão": "Floor", "Plano": "Plane", "Núcleo": "Core",
    "Pé da cadeira": "Chair leg",
    "importado · sessão": "imported · session",
    "Modelos importados ficam só nesta sessão —": "Imported models stay only in this session —",
    "exporte em GLB para levá-los junto.": "export as GLB to take them with you.",
    "para exportar com ele, use Exportar GLB (com importados) no passo 4.":
      "to export with it, use Export GLB (with imports) in step 4.",
    "(clique nele na cena ou na lista do passo 2) e envie a imagem de novo.":
      "(click it in the scene or in the step 2 list) and upload the image again.",
    "(textura do objeto selecionado).": "(selected object texture).",
    "(modelo 3D) e imagem": "(3D model) and image",
    "Pandora Canvas — Editor de Design": "Pandora Canvas — Design Editor",
    "◈ Pandora Canvas": "◈ Pandora Canvas",
    "Abrir design": "Open design", "Abrir design…": "Open design…",
    "Nome do design": "Design name", "Cartaz por IA": "Poster by AI",
    "Ex.: cartaz de inauguração de barbearia, promoção de corte":
      "E.g.: barbershop opening poster, haircut promotion",
    "Gerar cartaz editável": "Generate editable poster",
    "Cartaz gerado e editável. Ajuste textos/cores e salve.":
      "Poster generated and editable. Adjust texts/colors and save.",
    "Gerando cartaz com a IA…": "Generating poster with AI…",
    "Salve o design para checar a qualidade.": "Save the design to check quality.",
    "Brand Kit": "Brand Kit", "Nome da marca": "Brand name",
    "Direção visual": "Visual direction", "Primária": "Primary",
    "Destaque": "Accent", "Gradiente": "Gradient", "Gradiente até": "Gradient to",
    "Sólido": "Solid", "Criar brand kit": "Create brand kit",
    "Aplicar kit ao design": "Apply kit to design", "Nenhum kit": "No kits",
    "Elemento": "Element", "Excluir elemento": "Delete element",
    "Selecione um elemento no canvas ou nas camadas. Arraste para mover.":
      "Select an element on the canvas or in the layers. Drag to move.",
    "Texto": "Text", "Novo texto": "New text", "Imagem": "Image",
    "Retângulo": "Rectangle", "Círculo": "Circle", "Triângulo": "Triangle",
    "Linha": "Line", "Camadas": "Layers", "Camadas (topo = frente)": "Layers (top = front)",
    "Camada ↑": "Layer ↑", "Camada ↓": "Layer ↓",
    "Largura": "Width", "Altura": "Height", "Cor": "Color",
    "Fonte (px)": "Font (px)", "Negrito": "Bold", "Rotação°": "Rotation°",
    "Centro": "Center", "Esquerda": "Left", "Direita": "Right",
    "Ocultar": "Hide", "Bloquear": "Lock", "Qualidade": "Quality",
    "cópia": "copy",
    "E-mail": "Email", "e-mail de contato": "contact email",
    "Bem-vindo": "Welcome", "Bem-vinda": "Welcome",
    /* ---- suplemento: toasts/erros/GameVerse (auditoria i18n) ---- */
    "Ação": "Action", "Ações": "Actions", "inválida": "invalid", "válida": "valid",
    "Manutenção desligada.": "Maintenance off.", "Manutenção ligada.": "Maintenance on.",
    "Painel Admin disponível somente para o proprietário.":
      "Admin Panel available to the owner only.",
    "Período até": "Period until", "Visão geral": "Overview",
    "Alterações não salvas": "Unsaved changes",
    "Não foi possível abrir o artefato:": "Couldn't open the artifact:",
    "Artefatos ainda indisponíveis neste servidor.":
      "Artifacts still unavailable on this server.",
    "Não foi possível carregar os artefatos:": "Couldn't load the artifacts:",
    "E-mail verificado. Entre na sua conta.": "Email verified. Sign in to your account.",
    "Entre com o novo e-mail.": "Sign in with the new email.",
    "Se existir uma conta com esse e-mail, enviamos um link de redefinição para ele.":
      "If an account exists with that email, we've sent a reset link to it.",
    "Crie um jogo 2D jogável no navegador: descreva o tema, as regras e os controles.":
      "Create a 2D game playable in the browser: describe the theme, rules and controls.",
    "Crie um site/projeto para mim: descreva o objetivo, as páginas e o visual que você quer.":
      "Create a website/project for me: describe the goal, pages and look you want.",
    "Crie um jogo 3D jogável no navegador: descreva o gênero (corrida, plataforma 3D, arena/tiro ou exploração), o tema e os controles (teclado, mouse ou toque).":
      "Create a 3D game playable in the browser: describe the genre (racing, 3D platform, arena/shooter or exploration), theme and controls (keyboard, mouse or touch).",
    "Escreva um documento sobre:": "Write a document about:",
    "Crie uma automação para: descreva a tarefa repetitiva, a entrada e o resultado esperado.":
      "Create an automation for: describe the repetitive task, input and expected result.",
    "Adicione ao menos um nó ao fluxo.": "Add at least one node to the flow.",
    "Automação excluída.": "Automation deleted.",
    "Automação concluída: relatório gerado.": "Automation completed: report generated.",
    "Automação criada. Use “Executar agora” na lista.":
      "Automation created. Use “Run now” in the list.",
    "Automação existente": "Existing automation",
    "Carregando estúdios…": "Loading studios…",
    "Dê um nome à automação.": "Give the automation a name.",
    "Escreva o que pesquisar.": "Write what to research.",
    "Escreva pelo menos um slide.": "Write at least one slide.",
    "Extensão instalada.": "Extension installed.", "Extensão removida.": "Extension removed.",
    "Falha na geração de música.": "Music generation failed.",
    "Manifesto JSON inválido.": "Invalid JSON manifest.",
    "modelo em cache": "cached model", "Modo da IA": "AI mode",
    "Nenhuma ação pendente: projeto aprovado nas verificações.":
      "No pending action: project approved in the checks.",
    "Verificação enviada.": "Verification sent.",
    "Workspace criado e ativado.": "Workspace created and activated.",
    "Já existe conta com este e-mail. Entre pela tela de login — ou peça um link em Esqueci minha senha.":
      "An account with this email already exists. Sign in on the login screen — or request a link in Forgot my password.",
    "Não foi possível iniciar o ditado neste navegador.":
      "Couldn't start dictation in this browser.",
    "Ouvindo… fale e toque em Parar ditado ao terminar.":
      "Listening… speak and tap Stop dictation when done.",
    "Parar ditado": "Stop dictation", "Parar de ouvir": "Stop listening",
    "Sua conta foi criada, mas a sessão não foi mantida neste navegador. Entre pela tela de login com o e-mail e a senha que você acabou de cadastrar.":
      "Your account was created, but the session wasn't kept in this browser. Sign in on the login screen with the email and password you just registered.",
    "Preferência de notificação salva.": "Notification preference saved.",
    "Incluído no cadastro": "Included in sign-up",
    "Um jogo 2D jogável no navegador, com pontuação e fases.":
      "A 2D game playable in the browser, with score and levels.",
    "ativação pendente no servidor": "activation pending on the server",
    "até a ativação ser concluída.": "until activation is complete.",
    "Chamada de IA": "AI call",
    "Não foi possível copiar neste navegador.": "Couldn't copy in this browser.",
    "[saída truncada pelo limite do sandbox]": "[output truncated by the sandbox limit]",
    "Não foi possível executar:": "Couldn't run:",
    "Link incompleto. Peça um novo link na tela Esqueci minha senha.":
      "Incomplete link. Request a new link on the Forgot my password screen.",
    "Não foi possível ouvir:": "Couldn't listen:",
    "Não foi possível carregar os anexos:": "Couldn't load the attachments:",
    "Checkpoints ainda indisponíveis neste servidor.":
      "Checkpoints still unavailable on this server.",
    "Detalhes indisponíveis:": "Details unavailable:",
    "Não foi possível carregar os checkpoints:": "Couldn't load the checkpoints:",
    "Os arquivos atuais do projeto serão substituídos pelo estado guardado.":
      "The project's current files will be replaced by the saved state.",
    "executável": "executable", "Executável pronto para baixar.":
      "Executable ready to download.",
    "Versão de": "Version of",
    "Desativada · fora do contexto": "Disabled · out of context",
    "Ativada · no contexto": "Enabled · in context",
    "Memória excluída.": "Memory deleted.",
    "Não foi possível carregar as memórias:": "Couldn't load the memories:",
    "Editar e reenviar": "Edit and resend",
    "O pagamento deste plano está em ativação e abre em instantes.":
      "This plan's payment is being activated and opens in a moment.",
    "Não foi possível compartilhar neste navegador.":
      "Couldn't share in this browser.",
    "Geração interrompida antes da resposta.": "Generation stopped before the response.",
    "Geração interrompida. A resposta parcial foi salva.":
      "Generation stopped. The partial response was saved.",
    "A geração está demorando mais que o esperado.":
      "Generation is taking longer than expected.",
    "Salve o design e escolha um brand kit.": "Save the design and choose a brand kit.",
    "Ajuda da command palette": "Command palette help", "Navegação": "Navigation",
    "Descreva a cena primeiro — ex.: “um parque com árvores e um lago”.":
      "Describe the scene first — e.g.: “a park with trees and a lake”.",
    "Assento da cadeira": "Chair seat", "Encosto da cadeira": "Chair back",
    "Encosto do banco": "Bench back", "Tampo da mesa": "Table top",
    "Topo do pedestal": "Pedestal top", "Parque ao entardecer": "Park at dusk",
    "Planeta e luas": "Planet and moons",
    "Informe o e-mail do convidado.": "Enter the guest's email.",
    "AO VIVO": "LIVE", "GameVerse AO VIVO": "GameVerse LIVE",
    "Astra GameVerse — gameplay ao vivo comentada por IA, Breaking News, Wanted AI e Gamer DNA. Universo gamer original e fictício da Pandora Astra.":
      "Astra GameVerse — live gameplay commented by AI, Breaking News, Wanted AI and Gamer DNA. Pandora Astra's original, fictional gamer universe.",
    "Cartaz fictício cinematográfico": "Cinematic fictional poster",
    "Cidade fictícia": "Fictional city", "Combustível da noite": "Fuel of the night",
    "Comentários ao vivo da IA": "Live AI commentary",
    "Compartilhe sua tela e a IA comenta e narra sua gameplay em tempo real, detecta os melhores momentos e salva o corte para a reportagem. Você escolhe a tela, vê o indicador AO VIVO e para quando quiser — nada é gravado sem você mandar. Não modificamos jogo, arquivos nem servidores de terceiros: só interpretamos a tela compartilhada.":
      "Share your screen and the AI comments on and narrates your gameplay in real time, detects the best moments and saves the cut for the report. You choose the screen, see the LIVE indicator and stop whenever you want — nothing is recorded without your command. We don't modify games, files or third-party servers: we only interpret the shared screen.",
    "CORTE DO MOMENTO": "CUT OF THE MOMENT",
    "Criado por David Ferreira Magalhães · Conteúdo fictício gerado por IA · Sem afiliação com Rockstar Games ou qualquer franquia. Cidade, veículos, crimes e recompensas são inventados por você, só para diversão.":
      "Created by David Ferreira Magalhães · Fictional AI-generated content · No affiliation with Rockstar Games or any franchise. City, vehicles, crimes and rewards are invented by you, just for fun.",
    "Duração": "Duration", "Entrar ao vivo": "Go live",
    "Entre na Costa Neon ao pôr do sol: narração ao vivo da sua tela, plantão de notícias da sua melhor jogada, cartaz de procurado fictício e um card com a sua identidade de jogador — tudo gerado por IA, com a mesma qualidade em todos os planos.":
      "Enter Neon Coast at sunset: live narration of your screen, a news flash of your best play, a fictional wanted poster and a card with your player identity — all AI-generated, with the same quality on every plan.",
    "Escolha sua missão": "Choose your mission",
    "Estilo da reportagem": "Report style",
    "Ex.: 1 milhão de créditos fictícios": "E.g.: 1 million fictional credits",
    "Ex.: conversível roxo neon": "E.g.: neon purple convertible",
    "Ficha policial fictícia": "Fictional police record",
    "Identidade de jogador": "Player identity",
    "Modo de transmissão": "Broadcast mode",
    "Navegação da GameVerse": "GameVerse navigation",
    "Neon tropical cinematográfico": "Cinematic tropical neon",
    "O momento épico": "The epic moment", "Plantão Costa Neon": "Neon Coast News Flash",
    "Pré-visualização da tela compartilhada": "Shared screen preview",
    "Pôr do sol na orla": "Sunset on the waterfront",
    "Quatro estúdios, um só universo. Você manda no material, a IA produz — e nada sai daqui sem o seu comando.":
      "Four studios, one universe. You command the material, the AI produces — and nothing leaves here without your command.",
    "Selfie com consentimento → cartaz de procurado fictício com ficha, recompensa e desafio compartilhável. Você inventa a lenda: cidade, veículo e estilo da noite são seus.":
      "Selfie with consent → fictional wanted poster with record sheet, reward and shareable challenge. You invent the legend: city, vehicle and night style are yours.",
    "Seu perfil de jogador em card premium compartilhável. Ajuste os atributos do seu jeito de jogar e descubra seu arquétipo.":
      "Your player profile in a premium shareable card. Adjust the attributes of your play style and discover your archetype.",
    "transmissão local, só com seu consentimento": "local broadcast, only with your consent",
    "Veículo fictício": "Fictional vehicle", "Virar notícia": "Become the news",
    "Cartaz de procurado fictício gerado pela IA": "Fictional wanted poster generated by AI",
    "Enviando gameplay para a redação…": "Sending gameplay to the newsroom…",
    "Pacotes indisponíveis no momento. Recarregue a página para tentar de novo.":
      "Packs unavailable right now. Reload the page to try again.",
    "Progresso da reportagem": "Report progress",
    "Ver planos do Pandora Astra": "View Pandora Astra plans",
    "Aplicar alteração": "Apply change",
    "projeto nasce na primeira geração": "project is born on the first generation",
    "Restaurar este checkpoint? Os arquivos atuais":
      "Restore this checkpoint? The current files",
    "A câmera só liga com a sua permissão e desliga":
      "The camera only turns on with your permission and turns off",
    "falando um pouco mais devagar.": "speaking a little slower.",
    "Microfone e câmera só ligam com a sua permissão.":
      "Microphone and camera only turn on with your permission.",
    "Pedindo permissão do microfone…": "Asking for microphone permission…",
    "pela voz da Pandora — transcrição, mensagem e voz contam na cota do":
      "in Pandora's voice — transcription, message and voice count toward the quota of your",
    "Transcrição não funcionou:": "Transcription didn't work:",
    "Descreva a imagem.": "Describe the image.",
    "Descreva o vídeo que você quer.": "Describe the video you want.",
    "Crie um projeto primeiro para avaliar.": "Create a project first to evaluate.",
    "Escolha um arquivo de áudio.": "Choose an audio file.",
    "Escolha um documento de origem ou cole o texto do documento.":
      "Choose a source document or paste the document text.",
    "Escolha um fluxo salvo para carregar.": "Choose a saved flow to load.",
    "Escolha uma automação": "Choose an automation",
    "Escolha uma imagem para editar.": "Choose an image to edit.",
    "Mundo 3D jogável no navegador, com teclado, mouse ou toque. Veja o preview e baixe o ZIP.":
      "3D world playable in the browser, with keyboard, mouse or touch. See the preview and download the ZIP.",
    "Pagamento processado com segurança pelo Mercado Pago (Pix, boleto e cartão) ou Stripe (cartão). A assinatura só é ativada após a confirmação do pagamento pelo provedor.":
      "Payment processed securely by Mercado Pago (Pix, boleto and card) or Stripe (card). The subscription is only activated after the provider confirms payment.",
    "Texto (txt, md, json, csv, log) entra no contexto; imagem, áudio e PDF ficam guardados na conversa. Também dá para arrastar o arquivo para cá ou colar (Ctrl+V).":
      "Text (txt, md, json, csv, log) enters the context; image, audio and PDF are stored in the conversation. You can also drag the file here or paste it (Ctrl+V).",
    "· pode levar cerca de um minuto com a IA. Você pode fechar esta janela: a geração continua e o projeto aparece em Projetos.":
      "· may take about a minute with AI. You can close this window: generation continues and the project appears in Projects.",
    "Ficha Policial Fictícia": "Fictional Police Record",
    "Operação Policial": "Police Operation",
    "Pôr do Sol na Orla": "Sunset on the Waterfront",
    "Ex.: Falcão Neon": "E.g.: Neon Falcon",
    "Pagamento real e seguro: no Brasil via Mercado Pago (Pix/cartão), em inglês via Stripe (dólar). O crédito só libera após o pagamento ser confirmado pela API do provedor — voltar para esta página não libera sozinho. Reembolso ou chargeback remove os créditos do pacote. Créditos avulsos não expiram no mês. Arquivos expiram em 30 dias e podem ser excluídos.":
      "Real, secure payment: in Brazil via Mercado Pago (Pix/card), in English via Stripe (US dollars). Credit only unlocks after the provider API confirms payment — returning to this page does not unlock it by itself. A refund or chargeback removes the pack credits. One-off credits do not expire at month end. Files expire in 30 days and can be deleted.",
    "Abertura O problema A solução": "Opening\nThe problem\nThe solution",
    "Continuar ouvindo após a resposta": "Keep listening after the response"
  };

  /* Frases/trechos para textos compostos (ordem: mais longa primeiro). */
  var PHRASES = [
    ["Suporte e privacidade:", "Support and privacy:"],
    ["Suporte:", "Support:"], ["Contato:", "Contact:"],
    ["Pandora Astra · Vigência:", "Pandora Astra · Effective:"],
    ["Vigência:", "Effective:"],
    ["arquivo(s) neste checkpoint", "file(s) in this checkpoint"],
    ["arquivo(s)", "file(s)"], ["mensagem(ns)", "message(s)"],
    ["sessão(ões)", "session(s)"], ["de teste restantes", "trial messages left"],
    ["mensagens de teste restantes", "trial messages left"],
    ["mensagens gratuitas", "free messages"],
    ["créditos gamer", "gamer credits"], ["créditos", "credits"],
    ["posição na fila:", "queue position:"],
    ["Fonte lida:", "Source read:"], ["Link não lido:", "Link not read:"],
    ["modelo ", "model "], ["região ", "region "],
    ["entrada US$", "input US$"], ["saída US$", "output US$"],
    ["não estimado", "not estimated"], ["sem custo conhecido", "with unknown cost"],
    ["GPU: não detectada", "GPU: not detected"], ["não detectada", "not detected"],
    ["Carregando modelo", "Loading model"],
    ["Falha ao anexar:", "Failed to attach:"], ["Falha ao baixar:", "Failed to download:"],
    ["Falha no painel:", "Panel failure:"], ["Falha ao gerar o GLB:", "Failed to generate the GLB:"],
    ["Não consegui abrir", "Couldn't open"],
    ["Formato não aceito:", "Format not accepted:"],
    ["Envie .glb, .gltf ou .obj", "Send .glb, .gltf or .obj"],
    ["adicionado. Ajuste posição, rotação, escala e material aqui no passo 2.",
     "added. Adjust position, rotation, scale and material here in step 2."],
    ["à cena", "to the scene"], ["Adicionar", "Add"],
    ["criada pela IA com", "created by AI with"],
    ["aberta (seu papel:", "opened (your role:"],
    ["salva na sua conta (id", "saved to your account (id"],
    ["Convite enviado para", "Invite sent to"],
    ["Convite criado para", "Invite created for"],
    ["Compartilhe o link:", "Share the link:"],
    ["Entre na sua conta Pandora Astra (mesmo navegador) para salvar,",
     "Sign in to your Pandora Astra account (same browser) to save,"],
    ["exportar GLB funcionam sem entrar.", "GLB export work without signing in."],
    ["Confira se o arquivo é um GLB/GLTF/OBJ válido (GLTF com texturas",
     "Check that the file is a valid GLB/GLTF/OBJ (GLTF with textures"],
    ["externas: prefira o .glb, que traz tudo num arquivo só).",
     "external ones: prefer .glb, which bundles everything in one file)."],
    ["Textura", "Texture"], ["aplicada em", "applied to"], ["(nesta sessão;", "(in this session;"],
    ["Não foi possível carregar (", "Couldn't load ("],
    ["). Faça login no Pandora Astra e recarregue.",
     "). Sign in to Pandora Astra and reload."],
    ["Recebido! Seu protocolo é", "Received! Your protocol number is"],
    ["Guarde esse número.", "Keep that number."],
    ["Automação criada e agendada", "Automation created and scheduled"],
    ["A etapa", "Step"], ["precisa de uma automação existente.",
     "needs an existing automation."],
    ["Verificado:", "Checked:"], ["alerta(s) nesta checagem", "alert(s) in this check"],
    ["e-mail enviados", "emails sent"], ["falhas", "failures"],
    ["não configurado", "not configured"], ["pendentes", "pending"],
    ["enviados", "sent"], ["sincronizados:", "synced:"],
    ["descadastrados:", "unsubscribed:"], ["descadastros:", "unsubscribes:"],
    ["Aguardando confirmação:", "Awaiting confirmation:"],
    ["Resposta registrada:", "Response recorded:"],
    ["Nota atual", "Current note"], ["Atual:", "Current:"], ["Ativos:", "Active:"],
    ["Cadastro:", "Sign-up:"], ["Chave configurada:", "Key configured:"],
    ["Destino:", "Destination:"], ["MFA:", "MFA:"], ["Status:", "Status:"],
    ["Uso:", "Usage:"], ["Até", "Until"], ["de armazenamento", "of storage"],
    ["seu plano", "your plan"], ["a enviar", "to send"],
    ["Requisições medidas:", "Measured requests:"],
    ["Concorrência adaptativa (pressão", "Adaptive concurrency (pressure"],
    ["documentos", "documents"], ["mídia", "media"], ["indexação", "indexing"],
    ["processadores lógicos", "logical processors"], ["núcleos", "cores"],
    ["livres de", "free of"], ["livre", "free"], ["Disco", "Disk"],
    ["Retenção:", "Retention:"], ["cópias", "copies"],
    ["chave configurada:", "key configured:"],
    ["Não foi possível acessar", "Couldn't access"],
    ["a câmera", "the camera"], ["A câmera", "The camera"],
    ["Erro HTTP", "HTTP error"], ["Erro", "Error"],
    ["sem detalhe", "no detail"], ["erro desconhecido", "unknown error"],
    ["(configuração é do OWNER)", "(configuration is the OWNER's)"],
    ["Requer plano", "Requires plan"],
    ["Assinar", "Subscribe"], ["Salvar", "Save"],
    ["Versão", "Version"], ["Windows 64 bits", "64-bit Windows"],
    ["Baixar", "Download"], ["baixar", "download"],
    ["Falhou e créditos reembolsados:", "Failed and credits refunded:"],
    ["empolgação", "excitement"], ["restam", "left"],
    ["Clipe salvo:", "Clip saved:"], ["baixar clipe", "download clip"],
    ["(expira em", "(expires in"], ["dias)", "days)"],
    ["Sessão encerrada:", "Session ended:"], ["frames,", "frames,"],
    ["melhores momentos. Use os clipes salvos na Breaking News para a reportagem.",
     "best moments. Use the saved clips in Breaking News for the report."],
    ["Saldo:", "Balance:"], ["Visitante:", "Guest:"],
    ["A API ainda não fornece uso por modelo", "The API doesn't provide per-model usage yet"],
    ["Quando fornecer, mensagens, tokens e custo interno aparecem aqui por modelo.",
     "When it does, messages, tokens and internal cost will appear here per model."],
    ["tokens reais; custo interno só quando a API informar preço do modelo, sem estimativa inventada",
     "real tokens; internal cost only when the API reports the model price, with no invented estimate"],
    ["Modelos agora:", "Models now:"],
    ["Visitante e Free provam a mesma qualidade dos modelos ativos; o que muda entre planos é a quantidade.",
     "Guest and Free taste the same quality from the active models; what changes between plans is quantity."],
    ["Preços ativos:", "Active prices:"], ["não (a definir)", "no (to be defined)"],
    ["Dúvidas ou cancelamento:", "Questions or cancellation:"],
    ["Técnicos e segurança:", "Technical and security:"],
    ["O tratamento de dados pessoais segue a", "Personal data processing follows the"],
    ["(LGPD).", "(LGPD)."],
    ["Baixe um ZIP com perfil, projetos, arquivos, conversas, memórias, consumo e assinaturas.",
     "Download a ZIP with profile, projects, files, conversations, memories, usage and subscriptions."],
    ["Exportação ZIP", "ZIP export"],
    ["Sessões ativas", "Active sessions"],
    ["contém", "contains"],
    ["Prédio", "Building"], ["Pé da mesa", "Table leg"],
    ["método:", "method:"], ["Ex.:", "E.g.:"],
    ["Termos de Uso", "Terms of Use"],
    ["Política de Privacidade", "Privacy Policy"],
    ["Reclamações e Sugestões", "Complaints & Suggestions"]
  ];

  /* Meses/dias para datas por extenso. */
  var MONTHS = { janeiro: "January", fevereiro: "February", "março": "March",
    abril: "April", maio: "May", junho: "June", julho: "July",
    agosto: "August", setembro: "September", outubro: "October",
    novembro: "November", dezembro: "December" };
  var WEEKDAYS = { "segunda-feira": "Monday", "terça-feira": "Tuesday",
    "quarta-feira": "Wednesday", "quinta-feira": "Thursday",
    "sexta-feira": "Friday", "sábado": "Saturday", domingo: "Sunday" };

  function fmtNumEn(raw) {
    /* 1.234.567,89 -> 1,234,567.89 ; 19,90 -> 19.90 ; 1.234 -> 1,234 */
    var s = String(raw);
    if (/^\d{1,3}(\.\d{3})+(,\d+)?$/.test(s))
      return s.replace(/\./g, "\u0001").replace(",", ".").replace(/\u0001/g, ",");
    if (/^\d+,\d+$/.test(s)) return s.replace(",", ".");
    return s;
  }
  function timeEn(h, m) {
    h = +h; var ap = h >= 12 ? "PM" : "AM"; var h12 = h % 12 || 12;
    return h12 + ":" + String(m).padStart(2, "0") + " " + ap;
  }

  /* Padrões dinâmicos (aplicados sobre o texto já aparado). */
  var PATTERNS = [
    /* datas dd/mm/aaaa [hh:mm] -> mm/dd/yyyy [h:mm AM] */
    [/\b(\d{2})\/(\d{2})\/(\d{4})(?:[ ,]+(?:às\s*)?(\d{1,2}):(\d{2}))?\b/g,
      function (m, d, mo, y, h, mi) {
        return mo + "/" + d + "/" + y + (h ? ", " + timeEn(h, mi) : "");
      }],
    [/\b(\d{1,2}) de (janeiro|fevereiro|março|abril|maio|junho|julho|agosto|setembro|outubro|novembro|dezembro) de (\d{4})\b/gi,
      function (m, d, mo, y) { return MONTHS[mo.toLowerCase()] + " " + (+d) + ", " + y; }],
    [/\b(segunda-feira|terça-feira|quarta-feira|quinta-feira|sexta-feira|sábado|domingo)\b/gi,
      function (m) { return WEEKDAYS[m.toLowerCase()]; }],
    [/às (\d{1,2}):(\d{2})\b/g, function (m, h, mi) { return "at " + timeEn(h, mi); }],
    [/\b(\d{1,2})h(\d{2})\b/g, function (m, h, mi) { return timeEn(h, mi); }],
    /* relativos */
    [/\bhá (\d+) min\b/g, "$1 min ago"], [/\bhá (\d+) h\b/g, "$1 h ago"],
    [/\bhá (\d+) dias?\b/g, "$1 days ago"], [/\bhá (\d+) meses\b/g, "$1 months ago"],
    [/\bagora mesmo\b/gi, "just now"], [/\bhoje\b/gi, "today"],
    [/\bontem\b/gi, "yesterday"], [/\bamanhã\b/gi, "tomorrow"],
    /* contagens e dinâmicos frequentes */
    [/^(\d+) de (\d+) mensagens de teste restantes$/,
      "$1 of $2 trial messages left"],
    [/^Excluir o artefato "(.+)"\? Esta ação não tem desfazer\.$/,
      "Delete artifact \"$1\"? This can't be undone."],
    [/^Excluir o projeto "(.+)" e todos os arquivos\?$/,
      "Delete project \"$1\" and all its files?"],
    [/^Excluir o arquivo "(.+)"\?$/, "Delete file \"$1\"?"],
    [/^Excluir o checkpoint "(.+)"\?$/, "Delete checkpoint \"$1\"?"],
    [/^Restaurar o checkpoint "(.+)"/, "Restore checkpoint \"$1\""],
    [/^Remover "(.+)" da sua conta\?$/, "Remove \"$1\" from your account?"],
    [/^Abrir (.+) no editor$/, "Open $1 in the editor"],
    [/^Baixar anexo$/, "Download attachment"],
    [/^Remover anexo (.+)$/, "Remove attachment $1"],
    [/^Editor de (.+)$/, "Editor for $1"],
    [/^Assinar (.+)$/, "Subscribe to $1"],
    [/^Arquivo (.+) baixado\.$/, "File $1 downloaded."],
    [/^Cena "(.+)" salva na sua conta \(id (.+)\)\.$/,
      "Scene \"$1\" saved to your account (id $2)."],
    [/^Cena "(.+)" criada pela IA com (.+)$/, "Scene \"$1\" created by AI with $2"],
    [/^Cena "(.+)" aberta \(seu papel: (.+)\)\.$/, "Scene \"$1\" opened (your role: $2)."],
    [/^Convite enviado para (.+)\.$/, "Invite sent to $1."],
    [/^Convite criado para (.+) \(e-mail: (.+)\)\./, "Invite created for $1 (email: $2)."],
    [/^Saldo: (\d+)\/(\d+) créditos gamer \((.+)\)$/,
      "Balance: $1/$2 gamer credits ($3)"],
    [/^(\d+) créditos$/, "$1 credits"],
    [/^30s · (\d+) créditos$/, "30s · $1 credits"],
    [/^60s · (\d+) créditos$/, "60s · $1 credits"],
    [/^Fonte lida: /, "Source read: "],
    [/^Link não lido: /, "Link not read: "],
    [/^Atualizado (.+)$/, "Updated $1"],
    [/^Salvo às (.+)\.$/, "Saved at $1."],
    [/^Salvo agora$/, "Saved just now"],
    /* números pt -> en (milhar com ponto, decimal com vírgula) */
    [/\b\d{1,3}(?:\.\d{3})+(?:,\d+)?\b/g, function (m) { return fmtNumEn(m); }],
    [/\b\d+,\d{2}\b/g, function (m) { return fmtNumEn(m); }]
  ];

  /* Glossário de último recurso (só com marcador PT no texto). */
  var WORDS = {
    "você": "you", "seu": "your", "sua": "your", "seus": "your", "suas": "your",
    "meu": "my", "minha": "my", "meus": "my", "minhas": "my",
    "para": "for", "com": "with", "sem": "without", "não": "not",
    "nao": "not", "sim": "yes", "mais": "more", "menos": "less",
    "muito": "very", "pouco": "little", "ainda": "still", "já": "already",
    "também": "also", "só": "only", "apenas": "only", "cada": "each",
    "este": "this", "esta": "this", "isso": "this", "aqui": "here",
    "agora": "now", "depois": "later", "antes": "before", "quando": "when",
    "como": "how", "onde": "where", "qual": "which", "quais": "which",
    "todos": "all", "todas": "all", "todo": "all", "toda": "all",
    "outro": "other", "outra": "other", "outros": "others", "outras": "others",
    "novo": "new", "nova": "new", "novos": "new", "novas": "new",
    "primeiro": "first", "primeira": "first", "último": "last",
    "criar": "create", "crie": "create", "criado": "created", "criada": "created",
    "gerar": "generate", "gere": "generate", "gerado": "generated",
    "enviar": "send", "envie": "send", "enviado": "sent",
    "salvar": "save", "salve": "save", "salvo": "saved", "salva": "saved",
    "excluir": "delete", "excluído": "deleted", "remover": "remove",
    "abrir": "open", "abra": "open", "fechar": "close", "feche": "close",
    "baixar": "download", "baixe": "download", "editar": "edit",
    "buscar": "search", "pesquisar": "search", "ver": "view", "veja": "see",
    "entrar": "sign in", "sair": "sign out", "voltar": "go back",
    "continuar": "continue", "começar": "start", "comece": "start",
    "escolher": "choose", "escolha": "choose", "selecionar": "select",
    "adicionar": "add", "adicione": "add", "usar": "use", "use": "use",
    "fazer": "do", "faça": "do", "quer": "want", "quero": "I want",
    "pode": "can", "podem": "can", "precisa": "needs", "preciso": "I need",
    "projeto": "project", "projetos": "projects",
    "conversa": "conversation", "conversas": "conversations",
    "mensagem": "message", "mensagens": "messages",
    "arquivo": "file", "arquivos": "files",
    "conta": "account", "contas": "accounts",
    "plano": "plan", "planos": "plans", "preço": "price", "preços": "prices",
    "cota": "quota", "cotas": "quotas", "limite": "limit", "limites": "limits",
    "imagem": "image", "imagens": "images", "vídeo": "video", "vídeos": "videos",
    "voz": "voice", "vozes": "voices", "música": "music", "músicas": "songs",
    "jogo": "game", "jogos": "games", "cena": "scene", "cenas": "scenes",
    "nome": "name", "senha": "password", "perfil": "profile",
    "configurações": "settings", "configuração": "configuration",
    "suporte": "support", "ajuda": "help", "erro": "error", "erros": "errors",
    "falha": "failure", "falhas": "failures", "falhou": "failed",
    "carregando": "loading", "aguardando": "waiting", "processando": "processing",
    "executando": "running", "concluído": "completed", "concluída": "completed",
    "pendente": "pending", "pendentes": "pending", "ativo": "active",
    "ativa": "active", "disponível": "available", "indisponível": "unavailable",
    "grátis": "free", "gratuito": "free", "pago": "paid", "pagos": "paid",
    "pagamento": "payment", "assinatura": "subscription",
    "dia": "day", "dias": "days", "hora": "hour", "horas": "hours",
    "minuto": "minute", "minutos": "minutes", "segundo": "second",
    "segundos": "seconds", "mês": "month", "meses": "months",
    "ano": "year", "anos": "years", "vez": "time", "vezes": "times",
    "uso": "usage", "consumo": "usage", "tarefa": "task", "tarefas": "tasks",
    "notificação": "notification", "notificações": "notifications",
    "memória": "memory", "memórias": "memories",
    "automação": "automation", "automações": "automations",
    "programação": "coding", "código": "code", "documento": "document",
    "documentos": "documents", "texto": "text", "textos": "texts",
    "relatório": "report", "histórico": "history", "lista": "list",
    "item": "item", "itens": "items", "resultado": "result",
    "resultados": "results", "resposta": "response", "respostas": "responses",
    "pergunta": "question", "usuário": "user", "usuários": "users",
    "visitante": "guest", "cliente": "customer", "clientes": "customers",
    "qualidade": "quality", "quantidade": "quantity", "tamanho": "size",
    "formato": "format", "tipo": "type", "tipos": "types",
    "estado": "status", "status": "status", "versão": "version",
    "atualização": "update", "atualizado": "updated",
    "segurança": "security", "privacidade": "privacy", "termos": "terms",
    "dados": "data", "informação": "information", "informações": "information",
    "descrição": "description", "descreva": "describe",
    "conteúdo": "content", "título": "title", "categoria": "category",
    "categoria": "category", "categorias": "categories",
    "nenhum": "none", "nenhuma": "none", "nada": "nothing",
    "obrigado": "thank you", "olá": "hello",
    "câmera": "camera", "microfone": "microphone", "foto": "photo",
    "fotos": "photos", "áudio": "audio", "gravação": "recording",
    "tela": "screen", "janela": "window", "botão": "button",
    "campo": "field", "campos": "fields", "página": "page",
    "site": "website", "sites": "websites",
    "serviço": "service", "serviços": "services",
    "ferramenta": "tool", "ferramentas": "tools",
    "modelo": "model", "modelos": "models", "modo": "mode", "modos": "modes",
    "provedor": "provider", "servidor": "server", "máquina": "machine",
    "disco": "disk", "rede": "network",
    "conexão": "connection", "sessão": "session", "sessões": "sessions",
    "chave": "key", "link": "link",
    "crédito": "credit", "créditos": "credits",
    "cartaz": "poster", "legenda": "caption", "legendas": "captions",
    "narração": "narration", "roteiro": "script",
    "objeto": "object", "objetos": "objects", "forma": "shape",
    "formas": "shapes", "cor": "color", "cores": "colors",
    "luz": "light", "luzes": "lights", "fundo": "background",
    "posição": "position", "escala": "scale", "rotação": "rotation",
    "exportar": "export", "importar": "import",
    "colaboração": "collaboration", "convite": "invite",
    "membros": "members", "equipe": "team",
    "reclamação": "complaint", "reclamações": "complaints",
    "sugestão": "suggestion", "sugestões": "suggestions",
    "dúvida": "question", "dúvidas": "questions",
    "cancelamento": "cancellation", "cancelar": "cancel",
    "renovação": "renewal", "reembolso": "refund",
    "direitos": "rights", "lei": "law", "legal": "legal",
    "crianças": "children", "adolescentes": "adolescents",
    "empresa": "company", "empresas": "companies",
    "profissionais": "professionals", "criadores": "creators",
    "potência": "power", "produção": "production",
    "volume": "volume", "amostra": "sample", "potencial": "potential",
    "verdadeiro": "true",
    "início": "home", "principal": "main", "geral": "general",
    "público": "public", "privado": "private",
    "claro": "light", "escuro": "dark", "tema": "theme",
    "idioma": "language", "português": "Portuguese",
    "inglês": "English", "espanhol": "Spanish",
    "brasil": "Brazil", "brasileiro": "Brazilian",
    "cartão": "card", "boleto": "boleto", "moeda": "currency",
    "mensal": "monthly", "diário": "daily", "semanal": "weekly",
    "automático": "automatic", "manual": "manual",
    "rápido": "fast", "lento": "slow", "máximo": "maximum",
    "mínimo": "minimum", "total": "total", "médio": "average",
    "bom": "good", "boa": "good", "melhor": "best", "maior": "bigger",
    "menor": "smaller", "alto": "high", "baixo": "low",
    "longo": "long", "curto": "short", "grande": "big", "pequeno": "small",
    "de": "of", "do": "of the", "da": "of the", "dos": "of the",
    "das": "of the", "em": "in", "no": "in the", "na": "in the",
    "nos": "in the", "nas": "in the", "ao": "to the", "à": "to the",
    "aos": "to the", "um": "a", "uma": "a", "uns": "some", "umas": "some",
    "que": "that", "e": "and", "ou": "or", "se": "if", "por": "by",
    "pelo": "by the", "pela": "by the", "é": "is", "são": "are",
    "está": "is", "estão": "are", "foi": "was", "foram": "were",
    "ser": "be", "tem": "has", "têm": "have", "há": "there is",
    "ele": "he", "ela": "she", "eles": "they", "elas": "they",
    "nós": "we", "vocês": "you", "eu": "I", "mas": "but",
    "porque": "because", "então": "then", "assim": "so",
    "os": "the", "as": "the", "bem-vindo": "welcome", "bem-vinda": "welcome",
    "vídeo-ensaio": "video essay", "obrigada": "thank you",
    "alguma": "some", "algum": "some", "sobre": "about", "ia": "AI",
    "entre": "between", "até": "until", "desde": "since",
    "durante": "during", "através": "through", "qualquer": "any",
    "contato": "contact", "vendas": "sales", "pediu": "asked for",
    "relatório": "report", "novo": "new"
  };

  /* ================= Motor de tradução ================= */
  var PT_MARKER = /[ãõçáéíóúâêôà]|\b(você|para|com|sem|não|criar|projeto|conversa|mensagem|arquivo|baixar|conta|plano|salvar|excluir|enviar|gerar|imagem|vídeo|voz|música|jogo|perfil|nome|senha|erro|falha|nenhum|nenhuma|seu|sua|agora|ainda|já|dia|dias|hora|mês|vez|buscar|tema|claro|escuro|ativo|pendente|concluído|falhou|grátis|uso|consumo|nova|novo|abrir|fechar|voltar|suporte|termos|privacidade|configurações|estúdio|automação|programação|código|memória|notificações|tarefas|créditos|sessão|versão|descrição|conteúdo|título|usuário|visitante|qualidade|quantidade|limite|cota|preço|pagamento|assinatura|segurança|dados|informações|resposta|pergunta|resultado|histórico|relatório|documento|texto|ferramentas|serviços|modelo|provedor|servidor|conexão|chave|cartaz|câmera|microfone|foto|áudio|tela|botão|página|objeto|objetos|cena|cor|fundo|posição|escala|rotação|exportar|convite|equipe|reclamações|sugestões|dúvidas|cancelamento|direitos|crianças|empresas|potência|produção|amostra|potencial|início|idioma|português|cartão|mensal|diário|semanal|automático|rápido|máximo|total|melhor|maior|menor)\b/i;

  var phrasesSorted = PHRASES.slice().sort(function (a, b) {
    return b[0].length - a[0].length;
  });
  var wordKeys = Object.keys(WORDS).sort(function (a, b) {
    return b.length - a.length;
  });
  function escRe(s) { return s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&"); }
  var WORD_RE = new RegExp(
    "(?<![\\p{L}\\p{N}_-])(" + wordKeys.map(escRe).join("|") + ")(?![\\p{L}\\p{N}_-])",
    "giu");

  function applyPatterns(s) {
    for (var i = 0; i < PATTERNS.length; i++)
      s = s.replace(PATTERNS[i][0], PATTERNS[i][1]);
    return s;
  }
  function applyPhrases(s) {
    for (var i = 0; i < phrasesSorted.length; i++) {
      var pt = phrasesSorted[i][0];
      if (s.indexOf(pt) !== -1) s = s.split(pt).join(phrasesSorted[i][1]);
    }
    return s;
  }
  function applyWords(s) {
    return s.replace(WORD_RE, function (m) {
      var en = WORDS[m.toLowerCase()];
      if (!en) return m;
      if (m === m.toUpperCase() && m.length > 1) return en.toUpperCase();
      if (m[0] === m[0].toUpperCase()) return en[0].toUpperCase() + en.slice(1);
      return en;
    });
  }

  /* Traduz uma string. opts.content=true: zona de conteúdo do usuário/IA
   * (só exato + padrões seguros, sem frase/glossário). */
  var PROPER = ["Mercado Pago", "Pandora Astra", "David Ferreira Magalhães",
    "Costa Neon", "GameVerse", "OpenHands", "GPT-6.3 Astra", "Grok 4.7",
    "Claude Opus 5.6", "Microsoft Azure", "Azure OpenAI", "WhatsApp",
    "Google Authenticator", "Marco Civil da Internet", "LGPD", "ANPD"];
  function translateText(input, opts) {
    if (input == null) return input;
    var s = String(input);
    var lead = (s.match(/^\s*/) || [""])[0];
    var trail = (s.match(/\s*$/) || [""])[0];
    var core = s.trim();
    if (!core) return s;
    var norm = core.replace(/\s+/g, " ");
    if (Object.prototype.hasOwnProperty.call(DICT, core))
      return lead + DICT[core] + trail;
    if (Object.prototype.hasOwnProperty.call(DICT, norm))
      return lead + DICT[norm] + trail;
    var out = applyPatterns(norm);
    if (opts && opts.content) return lead + out + trail;
    var vault = [];
    out = out.replace(/[\w.+-]+@[\w-]+(?:\.[\w-]+)+|https?:\/\/[^\s]+|\b[\w-]+(?:\.[\w-]+)+\b/g,
      function (m) { var t="\uE000"+vault.length+"\uE001"; vault.push(m); return t; });
    PROPER.forEach(function (name) {
      if (out.indexOf(name) !== -1) {
        var token = "\uE000" + vault.length + "\uE001";
        vault.push(name);
        out = out.split(name).join(token);
      }
    });
    if (PT_MARKER.test(out)) out = applyPhrases(out);
    if (PT_MARKER.test(out)) out = applyWords(out);
    vault.forEach(function (name, i) {
      out = out.split("\uE000" + i + "\uE001").join(name);
    });
    return lead + out + trail;
  }

  /* Formatadores p/ outras frentes (Intl, locale do idioma atual). */
  var currentLang = "pt";
  function locale() { return currentLang === "en" ? "en-US" : "pt-BR"; }
  function formatNumber(n, opts) {
    return new Intl.NumberFormat(locale(), opts).format(n);
  }
  function formatDate(d, opts) {
    return new Intl.DateTimeFormat(locale(),
      opts || { dateStyle: "short", timeStyle: "short" }).format(new Date(d));
  }
  function formatMoneyBRL(cents) {
    return new Intl.NumberFormat(locale(),
      { style: "currency", currency: "BRL" }).format(cents / 100);
  }

  /* Node (testes): exporta o motor sem tocar no DOM. */
  if (typeof module !== "undefined" && module.exports) {
    module.exports = { DICT: DICT, PHRASES: PHRASES, WORDS: WORDS,
      translateText: translateText, formatNumber: formatNumber,
      formatDate: formatDate, formatMoneyBRL: formatMoneyBRL,
      _setLang: function (l) { currentLang = l; } };
  }
  if (typeof document === "undefined") return;

  /* ================= Estado / persistência ================= */
  var STORAGE_KEY = "pandora-lang";
  function normLang(v) {
    if (!v) return null;
    v = String(v).toLowerCase();
    if (v.indexOf("en") === 0) return "en";
    if (v.indexOf("pt") === 0) return "pt";
    return null; /* es etc.: UI só PT/EN por ora */
  }
  var queryLang = null;
  try {
    queryLang = normLang(new URLSearchParams(location.search).get("lang"));
  } catch (e) { /* sem URLSearchParams */ }
  var storedLang = null;
  try { storedLang = normLang(localStorage.getItem(STORAGE_KEY)); } catch (e) {}
  var pathLang = /^\/en(\/|$)/.test(location.pathname) ? "en" : null;
  currentLang = queryLang || pathLang || storedLang || "pt";
  var loggedIn = false;

  function persist(lang) {
    try { localStorage.setItem(STORAGE_KEY, lang === "en" ? "en" : "pt-BR"); } catch (e) {}
    try {
      var url = new URL(location.href);
      if (url.searchParams.get("lang") !== lang) {
        url.searchParams.set("lang", lang);
        history.replaceState(null, "", url);
      }
    } catch (e) {}
  }
  function syncProfile(lang) {
    /* Só faz sentido logado; 401 (visitante) é ignorado em silêncio. */
    try {
      fetch("/api/v1/profile", {
        method: "PATCH", credentials: "same-origin",
        headers: { "Content-Type": "application/json",
                   "X-Requested-With": "PandoraAstra" },
        body: JSON.stringify({ language: lang === "en" ? "en" : "pt-BR" })
      }).catch(function () {});
    } catch (e) {}
  }

  /* ================= DOM: traduzir / restaurar ================= */
  var SKIP_TAGS = { SCRIPT: 1, STYLE: 1, CODE: 1, PRE: 1, TEXTAREA: 1,
                    INPUT: 1, NOSCRIPT: 1, SVG: 1 };
  var CONTENT_SEL = ".msg-body,.editor-body,.studio-pre,.sandbox-out," +
    ".line-numbers,[contenteditable='true'],[data-i18n-skip]";
  var ATTRS = ["title", "placeholder", "aria-label", "alt"];
  var textState = new WeakMap();   /* node -> {orig, shown} */
  var attrState = new WeakMap();   /* el -> {attr:{orig,shown}} */
  var trackedText = new Set(), trackedAttr = new Set();
  var origTitle = null, shownTitle = null;

  function inContentZone(node) {
    var el = node.nodeType === 1 ? node : node.parentElement;
    return !!(el && el.closest && el.closest(CONTENT_SEL));
  }
  function translateNode(node) {
    var parent = node.parentElement;
    if (!parent || SKIP_TAGS[parent.tagName]) return;
    if (parent.closest && parent.closest("[data-i18n-ui]")) return;
    var val = node.nodeValue;
    if (!val || !val.trim()) return;
    var st = textState.get(node);
    if (st && val === st.shown) return;          /* já traduzido por nós */
    var orig = val;
    var shown = translateText(orig, { content: inContentZone(node) });
    textState.set(node, { orig: orig, shown: shown });
    trackedText.add(node);
    if (shown !== val) node.nodeValue = shown;
  }
  function translateAttrs(el) {
    if (!el.getAttribute) return;
    if (el.closest && el.closest("[data-i18n-ui]")) return;
    var per = attrState.get(el) || {};
    var changed = false;
    ATTRS.forEach(function (attr) {
      var val = el.getAttribute(attr);
      if (!val || !val.trim()) return;
      var st = per[attr];
      if (st && val === st.shown) return;
      var shown = translateText(val, { content: attr === "title" && inContentZone(el) });
      per[attr] = { orig: val, shown: shown };
      changed = true;
      if (shown !== val) el.setAttribute(attr, shown);
    });
    /* meta description */
    if (el.tagName === "META" && el.getAttribute("name") === "description") {
      var c = el.getAttribute("content");
      if (c && !(per.content && c === per.content.shown)) {
        var shownC = translateText(c);
        per.content = { orig: c, shown: shownC };
        changed = true;
        if (shownC !== c) el.setAttribute("content", shownC);
      }
    }
    if (changed) { attrState.set(el, per); trackedAttr.add(el); }
  }
  function translateTree(root) {
    if (!root) return;
    if (root.nodeType === 3) { translateNode(root); return; }
    if (root.nodeType !== 1 && root.nodeType !== 9) return;
    if (root.nodeType === 1) translateAttrs(root);
    var walker = document.createTreeWalker(root,
      NodeFilter.SHOW_TEXT | NodeFilter.SHOW_ELEMENT);
    var n;
    while ((n = walker.nextNode())) {
      if (n.nodeType === 3) translateNode(n);
      else translateAttrs(n);
    }
    translateTitle();
  }
  function translateTitle() {
    var t = document.title;
    if (!t || t === shownTitle) return;
    origTitle = t;
    shownTitle = translateText(t);
    if (shownTitle !== t) document.title = shownTitle;
  }
  function restoreAll() {
    trackedText.forEach(function (node) {
      var st = textState.get(node);
      if (st && node.isConnected && node.nodeValue === st.shown)
        node.nodeValue = st.orig;
      if (!node.isConnected) trackedText.delete(node);
    });
    trackedAttr.forEach(function (el) {
      var per = attrState.get(el);
      if (per && el.isConnected) {
        Object.keys(per).forEach(function (attr) {
          if (el.getAttribute(attr) === per[attr].shown)
            el.setAttribute(attr, per[attr].orig);
        });
      }
      if (!el.isConnected) trackedAttr.delete(el);
    });
    if (origTitle && document.title === shownTitle) document.title = origTitle;
    shownTitle = null;
  }

  /* ================= Seletor PT|EN ================= */
  var CSS = ".pandora-lang{display:inline-flex;align-items:center;gap:2px;" +
    "border:1px solid rgba(161,172,194,.45);border-radius:999px;padding:2px;" +
    "background:rgba(127,140,170,.12);font:600 12px/1 system-ui,sans-serif;" +
    "flex:none;margin:4px}" +
    ".pandora-lang button{border:0;background:transparent;color:inherit;" +
    "opacity:.65;padding:5px 9px;border-radius:999px;cursor:pointer;font:inherit}" +
    ".pandora-lang button[aria-pressed='true']{opacity:1;color:#fff;" +
    "background:linear-gradient(120deg,#8366FF,#5B7CFF)}" +
    ".pandora-lang-fixed{position:fixed;top:10px;right:10px;z-index:9999;" +
    "background:rgba(13,17,32,.92);color:#F4F6FC}";
  function ensureStyle() {
    if (document.getElementById("pandora-i18n-style")) return;
    var st = document.createElement("style");
    st.id = "pandora-i18n-style";
    st.textContent = CSS;
    (document.head || document.documentElement).appendChild(st);
  }
  function makeSelector(fixed) {
    var wrap = document.createElement("span");
    wrap.className = "pandora-lang" + (fixed ? " pandora-lang-fixed" : "");
    wrap.setAttribute("data-i18n-ui", "1");
    wrap.setAttribute("role", "group");
    wrap.setAttribute("aria-label", "Idioma / Language");
    [["pt", "PT"], ["en", "EN"]].forEach(function (pair) {
      var b = document.createElement("button");
      b.type = "button";
      b.textContent = pair[1];
      b.dataset.lang = pair[0];
      b.setAttribute("aria-pressed", currentLang === pair[0] ? "true" : "false");
      b.title = pair[0] === "pt" ? "Português" : "English";
      b.addEventListener("click", function () {
        setLang(pair[0], { sync: true });
      });
      wrap.appendChild(b);
    });
    return wrap;
  }
  function refreshSelectors() {
    document.querySelectorAll(".pandora-lang button").forEach(function (b) {
      b.setAttribute("aria-pressed",
        b.dataset.lang === currentLang ? "true" : "false");
    });
  }
  /* Topo/sidebar + visitante + acesso + páginas avulsas. */
  var PLACEMENTS = [
    [".topbar-actions", "prepend"],       /* shell logado (topo) */
    [".sidebar-foot", "prepend"],         /* shell logado (sidebar) */
    [".guest-topbar .spacer", "after"],   /* visitante */
    [".auth-card", "prepend"],            /* login/cadastro/baixar */
    ["body > header", "append"],          /* gameverse */
    [".card", "prepend"]                  /* offline */
  ];
  function ensureSelectors() {
    ensureStyle();
    var placed = false;
    PLACEMENTS.forEach(function (p) {
      document.querySelectorAll(p[0]).forEach(function (host) {
        placed = true;
        if (host.querySelector(":scope > .pandora-lang") ||
            (p[1] === "after" && host.nextElementSibling &&
             host.nextElementSibling.classList.contains("pandora-lang")))
          return;
        var sel = makeSelector(false);
        if (p[1] === "prepend") host.prepend(sel);
        else if (p[1] === "after") host.after(sel);
        else host.appendChild(sel);
      });
    });
    if (!placed && document.body &&
        !document.querySelector(".pandora-lang-fixed"))
      document.body.appendChild(makeSelector(true));
    refreshSelectors();
  }

  /* Links internos das páginas bilíngues acompanham o idioma:
     EN -> /en/planos etc.; PT restaura o href original. Assets, API
     e links externos nunca são tocados. */
  var LOCALIZED_PATHS = ["/", "/planos", "/cadastro", "/entrar", "/login",
    "/recuperar-senha", "/redefinir-senha", "/termos", "/privacidade",
    "/perfil", "/admin", "/baixar", "/gameverse"];
  function rewriteInternalLinks(root) {
    var scope = root && root.querySelectorAll ? root : document;
    var links = [];
    if (scope.tagName === "A") links.push(scope);
    scope.querySelectorAll("a[href]").forEach(function (a) { links.push(a); });
    links.forEach(function (a) {
      var href = a.getAttribute("href") || "";
      if (href.charAt(0) !== "/" || href.charAt(1) === "/") return;
      var path = href.split(/[?#]/)[0];
      var suffix = href.slice(path.length);
      var base = path === "/en" ? "/"
        : path.indexOf("/en/") === 0 ? path.slice(3) : path;
      if (LOCALIZED_PATHS.indexOf(base) < 0) return;
      var next = currentLang === "en"
        ? (base === "/" ? "/en" : "/en" + base) + suffix
        : base + suffix;
      if (next !== href) a.setAttribute("href", next);
    });
  }

  /* ================= Aplicar idioma ================= */
  function applyLang() {
    document.documentElement.lang = currentLang === "en" ? "en" : "pt-BR";
    ensureSelectors();
    rewriteInternalLinks(document);
    if (currentLang === "en") translateTree(document);
    else restoreAll();
    refreshSelectors();
  }
  function setLang(lang, opts) {
    lang = normLang(lang);
    if (!lang) return;
    var changed = lang !== currentLang;
    currentLang = lang;
    persist(lang);
    applyLang();
    if (opts && opts.sync) syncProfile(lang);
    if (changed) {
      try {
        document.dispatchEvent(new CustomEvent("pandora-lang-change",
          { detail: { lang: lang } }));
      } catch (e) {}
    }
  }

  /* confirm/alert do app em PT -> traduz quando EN. */
  ["confirm", "alert"].forEach(function (name) {
    var orig = window[name];
    if (typeof orig !== "function") return;
    window[name] = function (msg) {
      return orig.call(window,
        currentLang === "en" && typeof msg === "string"
          ? translateText(msg) : msg);
    };
  });

  /* Perfil: seletor de idioma do formulário reflete na UI na hora
   * (o salvar do próprio formulário persiste no backend). */
  document.addEventListener("change", function (e) {
    var t = e.target;
    if (t && t.name === "language" && t.tagName === "SELECT") {
      var l = normLang(t.value);
      if (l && l !== currentLang) setLang(l, { sync: false });
    }
  }, true);
  window.addEventListener("storage", function (e) {
    if (e.key === STORAGE_KEY) {
      var l = normLang(e.newValue);
      if (l && l !== currentLang) { currentLang = l; applyLang(); }
    }
  });

  /* Observer: tudo que as outras frentes renderizarem depois. */
  var pending = new Set(), scheduled = false;
  function flush() {
    scheduled = false;
    if (currentLang !== "en") { pending.clear(); return; }
    var nodes = Array.from(pending);
    pending.clear();
    nodes.forEach(function (n) {
      if (n.isConnected) { translateTree(n); rewriteInternalLinks(n); }
    });
    ensureSelectors();
  }
  function queue(node) {
    pending.add(node);
    if (!scheduled) {
      scheduled = true;
      if (window.requestAnimationFrame) requestAnimationFrame(flush);
      setTimeout(flush, 50); /* aba em fundo: rAF pode pausar */
    }
  }
  var observer = new MutationObserver(function (muts) {
    if (currentLang !== "en") return;
    muts.forEach(function (m) {
      if (m.type === "childList")
        m.addedNodes.forEach(function (n) { queue(n); });
      else if (m.type === "characterData") queue(m.target);
      else if (m.type === "attributes") queue(m.target);
    });
  });

  function boot() {
    if (queryLang || pathLang) persist(currentLang);
    applyLang();
    if (document.body) {
      observer.observe(document.body, {
        childList: true, subtree: true, characterData: true,
        attributes: true, attributeFilter: ATTRS
      });
    }
    /* Sync com perfil: logado, user.language manda (salvo ?lang= explícito,
     * que vence e é gravado no perfil). Visitante: 401 ignorado. */
    try {
      fetch("/api/v1/auth/me", { credentials: "same-origin",
        headers: { "X-Requested-With": "PandoraAstra" } })
        .then(function (r) { return r.ok ? r.json() : null; })
        .then(function (data) {
          if (!data || !data.user) return;
          loggedIn = true;
          var profileLang = normLang(data.user.language);
          if (!profileLang) return;
          if (queryLang || pathLang) {
            var explicit = queryLang || pathLang;
            if (profileLang !== explicit) syncProfile(explicit);
          } else if (profileLang !== currentLang) {
            currentLang = profileLang;
            persist(profileLang);
            applyLang();
          }
        })
        .catch(function () {});
    } catch (e) {}
  }
  if (document.readyState === "loading")
    document.addEventListener("DOMContentLoaded", boot);
  else boot();

  window.PandoraI18n = {
    get lang() { return currentLang; },
    setLang: function (l) { setLang(l, { sync: true }); },
    t: function (s) { return currentLang === "en" ? translateText(s) : s; },
    formatNumber: formatNumber, formatDate: formatDate,
    formatMoneyBRL: formatMoneyBRL,
    get loggedIn() { return loggedIn; }
  };
})();
