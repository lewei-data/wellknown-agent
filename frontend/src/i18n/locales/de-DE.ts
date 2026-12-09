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
    "login": "Anmelden",
    "oidcLogin": "Mit OIDC anmelden",
    "oidcLoginWithProvider": "Mit {provider} anmelden",
    "redirectingToOIDC": "Weiterleitung zum Identitätsanbieter…",
    "orContinueWith": "Oder weiter mit",
    "oidcLoginFailed": "OIDC-Anmeldung fehlgeschlagen",
    "username": "Benutzername",
    "email": "E-Mail",
    "password": "Passwort",
    "confirmPassword": "Passwort bestätigen",
    "loggingIn": "Anmeldung läuft…",
    "register": "Registrieren",
    "registering": "Registrierung läuft…",
    "createAccount": "Konto erstellen",
    "haveAccount": "Sie haben bereits ein Konto?",
    "backToLogin": "Zurück zur Anmeldung",
    "loginHint": "Melden Sie sich an, um fortzufahren, oder erstellen Sie unten ein Konto, wenn Sie zum ersten Mal hier sind.",
    "firstTime": "Neu bei well known agent?",
    "registerSuccess": "Registrierung erfolgreich. Bitte melden Sie sich an",
    "registerFailed": "Registrierung fehlgeschlagen",
    "subtitle": "Melden Sie sich bei well known agent an – Agentenplattform, Wissensmanagement, Branchendaten und Analyseberichte",
    "registerSubtitle": "Erstellen Sie Ihr Konto und starten Sie mit der well known agent Plattform",
    "emailPlaceholder": "E-Mail-Adresse eingeben",
    "passwordPlaceholder": "Passwort eingeben",
    "confirmPasswordPlaceholder": "Passwort erneut eingeben",
    "usernamePlaceholder": "Benutzernamen eingeben",
    "emailRequired": "E-Mail-Adresse eingeben",
    "emailInvalid": "Gültiges E-Mail-Format eingeben",
    "passwordRequired": "Passwort eingeben",
    "passwordMinLength": "Das Passwort muss mindestens 8 Zeichen lang sein",
    "passwordMaxLength": "Das Passwort darf höchstens 32 Zeichen lang sein",
    "passwordMustContainLetter": "Das Passwort muss Buchstaben enthalten",
    "passwordMustContainLowercaseLetter": "Das Passwort muss Kleinbuchstaben enthalten",
    "passwordMustContainUppercaseLetter": "Das Passwort muss Großbuchstaben enthalten",
    "passwordMustContainNumber": "Das Passwort muss Ziffern enthalten",
    "passwordMustContainSpecialChar": "Das Passwort muss Sonderzeichen enthalten: {specialChars}",
    "usernameRequired": "Benutzernamen eingeben",
    "usernameMinLength": "Der Benutzername muss mindestens 2 Zeichen lang sein",
    "usernameMaxLength": "Der Benutzername darf höchstens 20 Zeichen lang sein",
    "usernameInvalid": "Der Benutzername darf nur Buchstaben, Ziffern, Unterstriche und chinesische Zeichen enthalten",
    "confirmPasswordRequired": "Passwort bestätigen",
    "passwordMismatch": "Die eingegebenen Passwörter stimmen nicht überein",
    "loginError": "Anmeldefehler, bitte E-Mail oder Passwort prüfen",
    "loginErrorRetry": "Anmeldefehler, bitte später erneut versuchen",
    "registerError": "Registrierungsfehler, bitte später erneut versuchen"
  },
  "inviteRegister": {
    "bannerTitle": "Sie wurden eingeladen, „{tenant}“ beizutreten",
    "bannerHint": "Füllen Sie die Angaben unten aus, um sich zu registrieren. Nach Abschluss der Registrierung treten Sie dem Team automatisch bei.",
    "bannerHintLogin": "Melden Sie sich an, um diesem Team automatisch beizutreten.",
    "invalidBody": "Bitten Sie Ihre einladende Person um einen neuen Link oder melden Sie sich mit einem bestehenden Konto an.",
    "joined": "Sie sind dem Team beigetreten."
  },
  "platform": {
    "subtitle": "Agentenplattform · Wissensmanagement · Branchendaten · Analyseberichte",
    "description": "well known agent ist eine Unternehmens-Agentenplattform, die Wissensmanagement, Branchendaten und Analyseberichte mit einer einheitlichen API und Multi-Agenten-Orchestrierung vereint.",
    "rag": "RAG-Suche",
    "agent": "Agentenausführung",
    "wiki": "Wiki-Kuratierung",
    "hybridSearch": "Hybride Suche",
    "multimodalParsing": "Multimodale Dokumentanalyse",
    "hybridSearchEngine": "Hybride Suche + Wissensgraph",
    "ragQandA": "Fragen und Antworten mit ReAct-Agent",
    "independentTenant": "Unabhängiger Arbeitsbereich",
    "fullApiAccess": "Vollständiger API-Zugriff",
    "carousel": {
      "agenticRagTitle": "Agentisches RAG",
      "agenticRagDesc": "ReAct-Schlussfolgern + Tool-Aufrufe + mehrstufiges Denken",
      "hybridSearchTitle": "Hybride Suchstrategie",
      "hybridSearchDesc": "BM25 + Vektoren + Wissensgraph",
      "wikiTitle": "Wiki-Wissensdatenbank",
      "wikiDesc": "Verdichtet Dokumente zu strukturiertem, verknüpftem Wissen",
      "smartDocRetrievalTitle": "Intelligente Dokumentensuche",
      "smartDocRetrievalDesc": "PDF/Word/Bild in mehreren Formaten"
    }
  },
  "language": {
    "languageSaved": "Spracheinstellungen gespeichert"
  },
  "common": {
    "failed": "Fehlgeschlagen"
  }
} as Dict)
