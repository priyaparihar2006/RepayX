export type LanguageCode = 'english'|'hindi'|'hinglish'|'tamil'|'telugu'|'kannada'|'malayalam'|'bengali'|'odia'|'assamese'|'marathi'|'gujarati'|'punjabi'|'urdu'|'nepali'|'bodo'|'manipuri'|'santali'|'maithili';
export interface RepayXLanguage { code: LanguageCode; locale: string; label: string; nativeLabel: string; direction: 'ltr'|'rtl'; whatsappText: boolean; voice: boolean; liveWhatsApp: boolean }
const row = (code:LanguageCode,locale:string,label:string,nativeLabel:string,direction:'ltr'|'rtl'='ltr',whatsappText=true,voice=false,liveWhatsApp=false):RepayXLanguage=>({code,locale,label,nativeLabel,direction,whatsappText,voice,liveWhatsApp});
// Live intent handling is English/Hinglish keyword based. Regional text is curated demo copy.
export const LANGUAGES:RepayXLanguage[]=[
 row('english','en-IN','English','English','ltr',true,true,true),row('hindi','hi-IN','Hindi','\u0939\u093f\u0928\u094d\u0926\u0940','ltr',true,true,true),row('hinglish','hi-Latn-IN','Hinglish','Hinglish','ltr',true,true,true),
 row('tamil','ta-IN','Tamil','\u0924\u092e\u093f\u0934\u094d'),row('telugu','te-IN','Telugu','\u0c24\u0c46\u0c32\u0c41\u0c17\u0c41'),row('kannada','kn-IN','Kannada','\u0c95\u0ca8\u0ccd\u0ca8\u0ca1'),row('malayalam','ml-IN','Malayalam','\u0d2e\u0d32\u0d2f\u0d3e\u0d33\u0d02'),
 row('bengali','bn-IN','Bengali','\u09ac\u09be\u0982\u09b2\u09be'),row('odia','or-IN','Odia','\u0b13\u0b21\u0b3c\u0b3f\u0b06'),row('assamese','as-IN','Assamese','\u0985\u09b8\u09ae\u09c0\u09af\u09bc\u09be'),row('marathi','mr-IN','Marathi','\u092e\u0930\u093e\u0920\u0940'),row('gujarati','gu-IN','Gujarati','\u0a97\u0ac1\u0a9c\u0ab0\u0abe\u0aa4\u0ac0'),row('punjabi','pa-IN','Punjabi','\u0a2a\u0a70\u0a1c\u0a3e\u0a2c\u0a40'),row('urdu','ur-IN','Urdu','\u0627\u0631\u062f\u0648','rtl'),
 row('nepali','ne-IN','Nepali','\u0928\u0947\u092a\u093e\u0932\u0940','ltr',false),row('bodo','brx-IN','Bodo','\u092c\u0921\u093c\u094b','ltr',false),row('manipuri','mni-IN','Manipuri (Meitei)','\u092e\u0948\u0924\u0947\u0908\u0932\u094b\u0928\u094d','ltr',false),row('santali','sat-IN','Santali','\u1c65\u1c5f\u1c71\u1c5b\u1c5f\u1c62\u1c64','ltr',false),row('maithili','mai-IN','Maithili','\u092e\u0948\u0925\u093f\u0932\u0940','ltr',false),
];
export const WHATSAPP_DEMO_LANGUAGES=LANGUAGES.filter(x=>x.whatsappText);
export const VOICE_PREVIEW_LANGUAGES=LANGUAGES.filter(x=>x.voice);
export const getLanguage=(code:LanguageCode)=>LANGUAGES.find(x=>x.code===code)??LANGUAGES[0];
