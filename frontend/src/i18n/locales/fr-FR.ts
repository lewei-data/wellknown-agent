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
    "login": "Connexion",
    "oidcLogin": "Se connecter avec OIDC",
    "oidcLoginWithProvider": "Se connecter avec {provider}",
    "redirectingToOIDC": "Redirection vers le fournisseur d’identité…",
    "orContinueWith": "Ou continuer avec",
    "oidcLoginFailed": "Échec de la connexion OIDC",
    "username": "Nom d’utilisateur",
    "email": "E-mail",
    "password": "Mot de passe",
    "confirmPassword": "Confirmer le mot de passe",
    "loggingIn": "Connexion…",
    "register": "S’inscrire",
    "registering": "Inscription…",
    "createAccount": "Créer un compte",
    "haveAccount": "Vous avez déjà un compte ?",
    "backToLogin": "Retour à la connexion",
    "loginHint": "Connectez-vous pour continuer, ou créez un compte ci-dessous si c’est votre première visite.",
    "firstTime": "Nouveau sur well known agent ?",
    "registerSuccess": "Inscription réussie. Veuillez vous connecter",
    "registerFailed": "Échec de l’inscription",
    "subtitle": "Connectez-vous à well known agent — plateforme d’agents, gestion des connaissances, données sectorielles et rapports d’analyse",
    "registerSubtitle": "Créez votre compte pour commencer avec la plateforme well known agent",
    "emailPlaceholder": "Saisissez votre adresse e-mail",
    "passwordPlaceholder": "Saisissez votre mot de passe",
    "confirmPasswordPlaceholder": "Saisissez à nouveau le mot de passe",
    "usernamePlaceholder": "Saisissez votre nom d’utilisateur",
    "emailRequired": "Saisissez votre adresse e-mail",
    "emailInvalid": "Saisissez un format d’e-mail valide",
    "passwordRequired": "Saisissez votre mot de passe",
    "passwordMinLength": "Le mot de passe doit contenir au moins 8 caractères",
    "passwordMaxLength": "Le mot de passe ne peut pas dépasser 32 caractères",
    "passwordMustContainLetter": "Le mot de passe doit contenir des lettres",
    "passwordMustContainLowercaseLetter": "Le mot de passe doit contenir des minuscules",
    "passwordMustContainUppercaseLetter": "Le mot de passe doit contenir des majuscules",
    "passwordMustContainNumber": "Le mot de passe doit contenir des chiffres",
    "passwordMustContainSpecialChar": "Le mot de passe doit contenir des caractères spéciaux : {specialChars}",
    "usernameRequired": "Saisissez votre nom d’utilisateur",
    "usernameMinLength": "Le nom d’utilisateur doit contenir au moins 2 caractères",
    "usernameMaxLength": "Le nom d’utilisateur ne peut pas dépasser 20 caractères",
    "usernameInvalid": "Le nom d’utilisateur ne peut contenir que des lettres, des chiffres, des traits de soulignement et des caractères chinois",
    "confirmPasswordRequired": "Confirmez le mot de passe",
    "passwordMismatch": "Les mots de passe saisis ne correspondent pas",
    "loginError": "Échec de la connexion, vérifiez l’e-mail ou le mot de passe",
    "loginErrorRetry": "Échec de la connexion, réessayez plus tard",
    "registerError": "Échec de l’inscription, réessayez plus tard"
  },
  "inviteRegister": {
    "bannerTitle": "Vous avez été invité à rejoindre « {tenant} »",
    "bannerHint": "Remplissez les informations ci-dessous pour vous inscrire. Vous rejoindrez automatiquement l’équipe une fois l’inscription terminée.",
    "bannerHintLogin": "Connectez-vous pour rejoindre automatiquement cette équipe.",
    "invalidBody": "Demandez à votre invitant d’envoyer un nouveau lien, ou connectez-vous avec un compte existant.",
    "joined": "Vous avez rejoint l’équipe."
  },
  "platform": {
    "subtitle": "Plateforme d’agents · Gestion des connaissances · Données sectorielles · Rapports d’analyse",
    "description": "well known agent est une plateforme d’agents d’entreprise qui réunit la gestion des connaissances, les données sectorielles et la génération de rapports d’analyse, avec une API unifiée et une orchestration multi-agents.",
    "rag": "Recherche RAG",
    "agent": "Exécution d’agents",
    "wiki": "Curation wiki",
    "hybridSearch": "Recherche hybride",
    "multimodalParsing": "Analyse multimodale des documents",
    "hybridSearchEngine": "Recherche hybride + graphe de connaissances",
    "ragQandA": "Q&R par agent ReAct",
    "independentTenant": "Espace de travail indépendant",
    "fullApiAccess": "Accès API complet",
    "carousel": {
      "agenticRagTitle": "RAG agentique",
      "agenticRagDesc": "Raisonnement ReAct + appels d’outils + réflexion multi-étapes",
      "hybridSearchTitle": "Stratégie de recherche hybride",
      "hybridSearchDesc": "BM25 + vecteurs + graphe de connaissances",
      "wikiTitle": "Base de connaissances wiki",
      "wikiDesc": "Transforme les documents en connaissances structurées et interconnectées",
      "smartDocRetrievalTitle": "Récupération intelligente de documents",
      "smartDocRetrievalDesc": "Analyse multi-format PDF/Word/image"
    }
  },
  "language": {
    "languageSaved": "Paramètres de langue enregistrés"
  },
  "common": {
    "failed": "Échec"
  }
} as Dict)
