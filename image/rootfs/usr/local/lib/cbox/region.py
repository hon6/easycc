"""Derive browser and glibc locales from the outbound country and time zone."""
from pathlib import Path
import re
import sys

# Choose one default in multilingual regions. An explicit preference wins.
DEFAULTS = dict(pair.split("_")[::-1] for pair in """
en_US en_GB en_CA en_AU en_NZ en_IE en_SG en_IN en_PH en_ZA
zh_HK zh_TW zh_CN zh_MO ja_JP ko_KR vi_VN th_TH ms_MY id_ID
fr_FR fr_LU nl_BE nl_NL de_CH de_DE de_AT it_IT es_ES es_MX
pt_BR pt_PT ru_RU uk_UA el_GR nb_NO sv_SE fi_FI da_DK is_IS
tr_TR he_IL ar_AE ar_SA ar_EG pl_PL cs_CZ ro_RO hu_HU
""".split())


def region(cc, tz, override="", supported="/usr/share/i18n/SUPPORTED"):
    available = sorted(set(re.findall(r"^([a-z]{2,3}_[A-Z]{2})\.UTF-8 ", Path(supported).read_text(), re.M)))
    cc = cc.upper()
    candidates = [loc for loc in available if loc.endswith("_" + cc)]
    lang = DEFAULTS.get(cc)
    if cc == "CA" and tz in ("America/Blanc-Sablon", "America/Montreal"):
        lang = "fr"
    if not lang:
        lang = next((v for v in ("en", "es", "fr", "ar", "pt") if v + "_" + cc in candidates), None)
    first = (lang + "_" + cc) if lang else next(iter(candidates), "en_US")
    if override:
        tag = override.split(",")[0].split(";")[0].strip().replace("-", "_")
        if re.fullmatch("[a-zA-Z]{2,3}(_[a-zA-Z]{2})?", tag):
            parts = tag.split("_")
            first = parts[0].lower() + "_" + (parts[1].upper() if len(parts) > 1 else first[-2:])
    lang = first.split("_")[0]
    locale = first if first in available else next((x for x in available if x.startswith(lang + "_")), "en_US")
    tag = first.replace("_", "-")
    accept = override or ", ".join(dict.fromkeys([tag, lang, "en"]))
    return locale, tag, accept


if __name__ == "__main__":
    print(*region(*sys.argv[1:4]), sep="|")
