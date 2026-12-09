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
    "login": "Iniciar sesión",
    "oidcLogin": "Iniciar sesión con OIDC",
    "oidcLoginWithProvider": "Iniciar sesión con {provider}",
    "redirectingToOIDC": "Redirigiendo al proveedor de identidad…",
    "orContinueWith": "O continuar con",
    "oidcLoginFailed": "Error al iniciar sesión con OIDC",
    "username": "Nombre de usuario",
    "email": "Correo electrónico",
    "password": "Contraseña",
    "confirmPassword": "Confirmar contraseña",
    "loggingIn": "Iniciando sesión…",
    "register": "Registrarse",
    "registering": "Registrando…",
    "createAccount": "Crear cuenta",
    "haveAccount": "¿Ya tienes una cuenta?",
    "backToLogin": "Volver al inicio de sesión",
    "loginHint": "Inicia sesión para continuar o crea una cuenta abajo si es tu primera vez.",
    "firstTime": "¿Nuevo en well known agent?",
    "registerSuccess": "Registro correcto. Inicia sesión",
    "registerFailed": "Error en el registro",
    "subtitle": "Inicia sesión en well known agent: plataforma de agentes, gestión del conocimiento, datos sectoriales e informes de análisis",
    "registerSubtitle": "Crea tu cuenta y empieza a usar la plataforma well known agent",
    "emailPlaceholder": "Introduce tu correo electrónico",
    "passwordPlaceholder": "Introduce tu contraseña",
    "confirmPasswordPlaceholder": "Introduce de nuevo la contraseña",
    "usernamePlaceholder": "Introduce tu nombre de usuario",
    "emailRequired": "Introduce tu correo electrónico",
    "emailInvalid": "Introduce un formato de correo válido",
    "passwordRequired": "Introduce tu contraseña",
    "passwordMinLength": "La contraseña debe tener al menos 8 caracteres",
    "passwordMaxLength": "La contraseña no puede superar los 32 caracteres",
    "passwordMustContainLetter": "La contraseña debe contener letras",
    "passwordMustContainLowercaseLetter": "La contraseña debe contener minúsculas",
    "passwordMustContainUppercaseLetter": "La contraseña debe contener mayúsculas",
    "passwordMustContainNumber": "La contraseña debe contener números",
    "passwordMustContainSpecialChar": "La contraseña debe contener caracteres especiales: {specialChars}",
    "usernameRequired": "Introduce tu nombre de usuario",
    "usernameMinLength": "El nombre de usuario debe tener al menos 2 caracteres",
    "usernameMaxLength": "El nombre de usuario no puede superar los 20 caracteres",
    "usernameInvalid": "El nombre de usuario solo puede contener letras, números, guiones bajos y caracteres chinos",
    "confirmPasswordRequired": "Confirma la contraseña",
    "passwordMismatch": "Las contraseñas no coinciden",
    "loginError": "Error al iniciar sesión; revisa el correo o la contraseña",
    "loginErrorRetry": "Error al iniciar sesión; inténtalo más tarde",
    "registerError": "Error en el registro; inténtalo más tarde"
  },
  "inviteRegister": {
    "bannerTitle": "Te han invitado a unirte a «{tenant}»",
    "bannerHint": "Completa los datos de abajo para registrarte. Te unirás al equipo automáticamente al terminar el registro.",
    "bannerHintLogin": "Inicia sesión para unirte a este equipo automáticamente.",
    "invalidBody": "Pide a quien te invitó que envíe un enlace nuevo o inicia sesión con una cuenta existente.",
    "joined": "Te has unido al equipo."
  },
  "platform": {
    "subtitle": "Plataforma de agentes · Gestión del conocimiento · Datos sectoriales · Informes de análisis",
    "description": "well known agent es una plataforma de agentes empresarial que reúne gestión del conocimiento, datos sectoriales e informes de análisis, con API unificada y orquestación multiagente.",
    "rag": "Búsqueda RAG",
    "agent": "Ejecución de agentes",
    "wiki": "Curación wiki",
    "hybridSearch": "Búsqueda híbrida",
    "multimodalParsing": "Análisis multimodal de documentos",
    "hybridSearchEngine": "Búsqueda híbrida + grafo de conocimiento",
    "ragQandA": "Preguntas y respuestas con agente ReAct",
    "independentTenant": "Espacio de trabajo independiente",
    "fullApiAccess": "Acceso completo a la API",
    "carousel": {
      "agenticRagTitle": "RAG agéntico",
      "agenticRagDesc": "Razonamiento ReAct + llamadas a herramientas + pensamiento multietapa",
      "hybridSearchTitle": "Estrategia de búsqueda híbrida",
      "hybridSearchDesc": "BM25 + vectores + grafo de conocimiento",
      "wikiTitle": "Base de conocimiento wiki",
      "wikiDesc": "Destila documentos en conocimiento estructurado e interconectado",
      "smartDocRetrievalTitle": "Recuperación inteligente de documentos",
      "smartDocRetrievalDesc": "Análisis multiformato de PDF/Word/imágenes"
    }
  },
  "language": {
    "languageSaved": "Preferencias de idioma guardadas"
  },
  "common": {
    "failed": "Error"
  }
} as Dict)
