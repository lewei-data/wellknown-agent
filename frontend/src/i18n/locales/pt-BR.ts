import enUS from './en-US'

type Dict = Record<string, unknown>
const en = enUS as Dict

function mergeDict(base: Dict, patch: Dict): Dict {
  const out: Dict = { ...base }
  for (const [key, value] of Object.entries(patch)) {
    const current = base[key]
    out[key] = value && typeof value === 'object' && !Array.isArray(value)
      && current && typeof current === 'object' && !Array.isArray(current)
      ? mergeDict(current as Dict, value as Dict)
      : value
  }
  return out
}

export default mergeDict(en, {
  "auth": {
    "login": "Entrar",
    "oidcLogin": "Entrar com OIDC",
    "oidcLoginWithProvider": "Entrar com {provider}",
    "redirectingToOIDC": "Redirecionando para o provedor de identidade…",
    "orContinueWith": "Ou continue com",
    "oidcLoginFailed": "Falha ao entrar com OIDC",
    "username": "Nome de usuário",
    "email": "E-mail",
    "password": "Senha",
    "confirmPassword": "Confirmar senha",
    "loggingIn": "Entrando…",
    "register": "Cadastrar",
    "registering": "Cadastrando…",
    "createAccount": "Criar conta",
    "haveAccount": "Já tem uma conta?",
    "backToLogin": "Voltar para o login",
    "loginHint": "Entre para continuar ou crie uma conta abaixo se for sua primeira vez.",
    "firstTime": "Novo no well known agent?",
    "registerSuccess": "Cadastro realizado. Faça login",
    "registerFailed": "Falha no cadastro",
    "subtitle": "Entre no well known agent — plataforma de agentes, gestão do conhecimento, dados setoriais e relatórios analíticos",
    "registerSubtitle": "Crie sua conta e comece a usar a plataforma well known agent",
    "emailPlaceholder": "Digite seu e-mail",
    "passwordPlaceholder": "Digite sua senha",
    "confirmPasswordPlaceholder": "Digite a senha novamente",
    "usernamePlaceholder": "Digite seu nome de usuário",
    "emailRequired": "Digite seu e-mail",
    "emailInvalid": "Digite um formato de e-mail válido",
    "passwordRequired": "Digite sua senha",
    "passwordMinLength": "A senha deve ter pelo menos 8 caracteres",
    "passwordMaxLength": "A senha não pode exceder 32 caracteres",
    "passwordMustContainLetter": "A senha deve conter letras",
    "passwordMustContainLowercaseLetter": "A senha deve conter letras minúsculas",
    "passwordMustContainUppercaseLetter": "A senha deve conter letras maiúsculas",
    "passwordMustContainNumber": "A senha deve conter números",
    "passwordMustContainSpecialChar": "A senha deve conter caracteres especiais: {specialChars}",
    "usernameRequired": "Digite seu nome de usuário",
    "usernameMinLength": "O nome de usuário deve ter pelo menos 2 caracteres",
    "usernameMaxLength": "O nome de usuário não pode exceder 20 caracteres",
    "usernameInvalid": "O nome de usuário só pode conter letras, números, sublinhados e caracteres chineses",
    "confirmPasswordRequired": "Confirme a senha",
    "passwordMismatch": "As senhas digitadas não coincidem",
    "loginError": "Erro ao entrar; verifique o e-mail ou a senha",
    "loginErrorRetry": "Erro ao entrar; tente novamente mais tarde",
    "registerError": "Erro no cadastro; tente novamente mais tarde"
  },
  "inviteRegister": {
    "bannerTitle": "Você foi convidado a entrar em \"{tenant}\"",
    "bannerHint": "Preencha os dados abaixo para se cadastrar. Você entrará na equipe automaticamente ao concluir o cadastro.",
    "bannerHintLogin": "Entre para entrar nesta equipe automaticamente.",
    "invalidBody": "Peça a quem convidou para enviar um novo link ou entre com uma conta existente.",
    "joined": "Você entrou na equipe."
  },
  "platform": {
    "subtitle": "Plataforma de agentes · Gestão do conhecimento · Dados setoriais · Relatórios analíticos",
    "description": "O well known agent é uma plataforma de agentes corporativa que reúne gestão do conhecimento, dados setoriais e relatórios analíticos, com API unificada e orquestração multiagente.",
    "rag": "Busca RAG",
    "agent": "Execução de agentes",
    "wiki": "Curadoria wiki",
    "hybridSearch": "Busca híbrida",
    "multimodalParsing": "Análise multimodal de documentos",
    "hybridSearchEngine": "Busca híbrida + grafo de conhecimento",
    "ragQandA": "Perguntas e respostas com agente ReAct",
    "independentTenant": "Espaço de trabalho independente",
    "fullApiAccess": "Acesso completo à API",
    "carousel": {
      "agenticRagTitle": "RAG agêntico",
      "agenticRagDesc": "Raciocínio ReAct + chamadas de ferramentas + pensamento em várias etapas",
      "hybridSearchTitle": "Estratégia de busca híbrida",
      "hybridSearchDesc": "BM25 + vetores + grafo de conhecimento",
      "wikiTitle": "Base de conhecimento wiki",
      "wikiDesc": "Destila documentos em conhecimento estruturado e interligado",
      "smartDocRetrievalTitle": "Recuperação inteligente de documentos",
      "smartDocRetrievalDesc": "Análise multiformato de PDF/Word/imagens"
    }
  },
  "language": {
    "languageSaved": "Preferências de idioma salvas"
  },
  "common": {
    "failed": "Falhou"
  }
} as Dict)
