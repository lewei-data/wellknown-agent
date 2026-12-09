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
    "login": "تسجيل الدخول",
    "oidcLogin": "تسجيل الدخول عبر OIDC",
    "oidcLoginWithProvider": "تسجيل الدخول عبر {provider}",
    "redirectingToOIDC": "جارٍ إعادة التوجيه إلى مزوّد الهوية…",
    "orContinueWith": "أو المتابعة باستخدام",
    "oidcLoginFailed": "فشل تسجيل الدخول عبر OIDC",
    "username": "اسم المستخدم",
    "email": "البريد الإلكتروني",
    "password": "كلمة المرور",
    "confirmPassword": "تأكيد كلمة المرور",
    "loggingIn": "جارٍ تسجيل الدخول…",
    "register": "إنشاء حساب",
    "registering": "جارٍ إنشاء الحساب…",
    "createAccount": "إنشاء حساب",
    "haveAccount": "لديك حساب بالفعل؟",
    "backToLogin": "العودة إلى تسجيل الدخول",
    "loginHint": "سجّل الدخول للمتابعة، أو أنشئ حسابًا أدناه إذا كانت هذه أول مرة لك.",
    "firstTime": "جديد على well known agent؟",
    "registerSuccess": "تم إنشاء الحساب بنجاح. يرجى تسجيل الدخول",
    "registerFailed": "فشل إنشاء الحساب",
    "subtitle": "سجّل الدخول إلى well known agent — منصة وكلاء وإدارة معرفة وبيانات قطاعية وتقارير تحليلية",
    "registerSubtitle": "أنشئ حسابك وابدأ استخدام منصة well known agent",
    "emailPlaceholder": "أدخل البريد الإلكتروني",
    "passwordPlaceholder": "أدخل كلمة المرور",
    "confirmPasswordPlaceholder": "أدخل كلمة المرور مرة أخرى",
    "usernamePlaceholder": "أدخل اسم المستخدم",
    "emailRequired": "أدخل البريد الإلكتروني",
    "emailInvalid": "أدخل تنسيق بريد إلكتروني صحيح",
    "passwordRequired": "أدخل كلمة المرور",
    "passwordMinLength": "يجب أن تتكون كلمة المرور من 8 أحرف على الأقل",
    "passwordMaxLength": "لا يمكن أن تتجاوز كلمة المرور 32 حرفًا",
    "passwordMustContainLetter": "يجب أن تحتوي كلمة المرور على أحرف",
    "passwordMustContainLowercaseLetter": "يجب أن تحتوي كلمة المرور على أحرف صغيرة",
    "passwordMustContainUppercaseLetter": "يجب أن تحتوي كلمة المرور على أحرف كبيرة",
    "passwordMustContainNumber": "يجب أن تحتوي كلمة المرور على أرقام",
    "passwordMustContainSpecialChar": "يجب أن تحتوي كلمة المرور على أحرف خاصة: {specialChars}",
    "usernameRequired": "أدخل اسم المستخدم",
    "usernameMinLength": "يجب أن يتكون اسم المستخدم من حرفين على الأقل",
    "usernameMaxLength": "لا يمكن أن يتجاوز اسم المستخدم 20 حرفًا",
    "usernameInvalid": "يمكن أن يحتوي اسم المستخدم على الأحرف والأرقام والشرطات السفلية والأحرف الصينية فقط",
    "confirmPasswordRequired": "أكّد كلمة المرور",
    "passwordMismatch": "كلمتا المرور غير متطابقتين",
    "loginError": "خطأ في تسجيل الدخول، يرجى التحقق من البريد أو كلمة المرور",
    "loginErrorRetry": "خطأ في تسجيل الدخول، يرجى المحاولة لاحقًا",
    "registerError": "خطأ في إنشاء الحساب، يرجى المحاولة لاحقًا"
  },
  "inviteRegister": {
    "bannerTitle": "تمت دعوتك للانضمام إلى \"{tenant}\"",
    "bannerHint": "املأ البيانات أدناه للتسجيل. ستنضم إلى الفريق تلقائيًا بعد اكتمال التسجيل.",
    "bannerHintLogin": "سجّل الدخول للانضمام إلى هذا الفريق تلقائيًا.",
    "invalidBody": "اطلب من مُرسل الدعوة رابطًا جديدًا، أو سجّل الدخول بحساب موجود.",
    "joined": "لقد انضممت إلى الفريق."
  },
  "platform": {
    "subtitle": "منصة وكلاء · إدارة المعرفة · بيانات القطاعات · تقارير تحليلية",
    "description": "well known agent منصة وكلاء للمؤسسات تجمع إدارة المعرفة وبيانات القطاعات والتقارير التحليلية، مع واجهة برمجية موحّدة وتنسيق متعدد الوكلاء.",
    "rag": "استرجاع RAG",
    "agent": "تنفيذ الوكلاء",
    "wiki": "تنسيق الويكي",
    "hybridSearch": "بحث هجين",
    "multimodalParsing": "تحليل المستندات متعدد الوسائط",
    "hybridSearchEngine": "بحث هجين + رسم بياني للمعرفة",
    "ragQandA": "أسئلة وأجوبة بوكيل ReAct",
    "independentTenant": "مساحة عمل مستقلة",
    "fullApiAccess": "وصول كامل إلى الواجهة البرمجية",
    "carousel": {
      "agenticRagTitle": "RAG وكيلي",
      "agenticRagDesc": "تفكير ReAct + استدعاء الأدوات + تفكير متعدد الخطوات",
      "hybridSearchTitle": "استراتيجية بحث هجينة",
      "hybridSearchDesc": "BM25 + المتجهات + رسم بياني للمعرفة",
      "wikiTitle": "قاعدة معرفة ويكي",
      "wikiDesc": "تقطير المستندات إلى معرفة منظمة ومترابطة",
      "smartDocRetrievalTitle": "استرجاع ذكي للمستندات",
      "smartDocRetrievalDesc": "تحليل متعدد التنسيقات PDF/Word/الصور"
    }
  },
  "language": {
    "languageSaved": "تم حفظ إعدادات اللغة"
  },
  "common": {
    "failed": "فشل"
  }
} as Dict)
