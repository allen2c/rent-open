// UI language: config.locale, unless this browser picked another one with the
// language switch (remembered in localStorage). Switching reloads the page.
import { config, type Locale } from "../config";
import { en, type Messages } from "./en";
import { zhTW } from "./zh-TW";

const CATALOGS: Record<Locale, Messages> = { en, "zh-TW": zhTW };
export const LOCALE_NAMES: Record<Locale, string> = { en: "English", "zh-TW": "中文" };
const LOCALE_KEY = "rent-open.locale";

function chosenLocale(): Locale {
  try {
    const saved = localStorage.getItem(LOCALE_KEY);
    if (saved && saved in CATALOGS) return saved as Locale;
  } catch {
    // storage unavailable: the config's language
  }
  return config.locale;
}

export const locale: Locale = chosenLocale();
export const t: Messages = CATALOGS[locale];

export function setLocale(next: Locale) {
  if (next === locale) return;
  try {
    localStorage.setItem(LOCALE_KEY, next);
  } catch {
    // not remembered: switch for this page load only
  }
  location.reload();
}

document.documentElement.lang = t.htmlLang;
document.title = t.appTitle;
