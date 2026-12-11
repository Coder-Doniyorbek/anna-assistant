"""🛡 Firibgarlikdan himoya: kiruvchi xabarda tipik firibgarlik belgilari bo'lsa — egasi ogohlantiriladi,
Anna esa bunday xabarga javob bermaydi (AI ham «scam» deb belgilasa).

Bu yerdagi qoidalar faqat ANIQ belgilarni ushlaydi (SMS/tasdiqlash kodi, karta ma'lumotlari, «pul tushdi —
havolaga kiring» va h.k.). Oddiy «kodni tashlab ber» (dasturchilar orasida) firibgarlik EMAS — shuning uchun
yolg'iz «kod» so'ziga qaramaymiz. Qolganini AI suhbat mazmunidan aniqlaydi.
"""
import re

_I = re.IGNORECASE | re.UNICODE

# (qoida, egasiga ko'rsatiladigan sabab)
_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"(sms|tasdiq\w*|tekshiruv|login|kirish|telegram|bank)\W{0,3}(kod|code|parol)|"
                r"\b(kod|code)\w*\W{0,3}(sms|smsdan|keldi|kelgan|ni\s+ayt)|"
                r"код\w*\s+из\s+смс|смс[\s-]*код|код\s+подтвержден|пришл\w+\s+код|verification\s+code|"
                r"one[\s-]?time\s+(code|password)|\botp\b", _I),
     "SMS/tasdiqlash kodini so'rayapti — bu kod bilan akkauntingizni o'g'irlashadi"),
    (re.compile(r"\bcvv\b|\bcvc\b|karta\w*\s+(raqam|nomer|muddat|ma'lumot)|"
                r"номер\w*\s+карт|срок\w*\s+действия\s+карт|card\s+(number|details)|\bpin[\s-]?kod", _I),
     "karta ma'lumotlarini (raqam, CVV, muddat) so'rayapti"),
    (re.compile(r"(pul|mablag'|to'lov|summa|выплат|деньги|компенсац)\w*.{0,40}"
                r"(tushdi|o'tkazildi|yuborildi|qaytarildi|ajratildi|начислен|поступил|переведен)"
                r".{0,80}(https?://|t\.me/|havola|ssilka|ссылк|link)", _I | re.DOTALL),
     "«pul tushdi — havolaga kiring» — tipik firibgarlik"),
    (re.compile(r"(yutdingiz|yutib\s+oldingiz|g'olib\s+bo'ldingiz|sovg'a\s+qilinadi|bepul\s+premium|"
                r"tekin\s+premium|вы\s+выиграли|розыгрыш|бесплатн\w+\s+premium|you\s+(have\s+)?won)", _I),
     "«siz yutdingiz / tekin Premium» — tipik firibgarlik"),
    (re.compile(r"(ovoz\s+bering|голосу\w+\s+за).{0,60}(https?://|t\.me/)", _I | re.DOTALL),
     "«ovoz bering» havolasi — akkaunt o'g'irlashning keng tarqalgan usuli"),
    (re.compile(r"https?://\S*(bit\.ly|tinyurl|cutt\.ly|is\.gd|clck\.ru|goo\.su|t\.ly|rb\.gy|shorturl)\S*", _I),
     "qisqartirilgan (yashirin) havola"),
    # faqat domen qismiga qaraladi: telegram.org, click.uz, payme.uz — rasmiy; telegram-premium.com — soxta
    (re.compile(r"https?://(?:[\w-]+\.)*[\w-]*(telegram|teleqram|telgram|premium|gift|nft|airdrop|click|payme|"
                r"uzcard|humo)[\w-]*\.(?!(?:org|me|uz)\b)[a-z]{2,}(?=[/\s?#:]|$)", _I),
     "rasmiy saytga o'xshatilgan soxta havola"),
    (re.compile(r"\.(apk|exe|scr|bat|msi)\b", _I),
     "o'rnatiladigan fayl (.apk/.exe) — virus bo'lishi mumkin"),
]


# Kam xavfli (ko'pincha oddiy reklama-spam): notanishdan kelsa egasi bezovta qilinmaydi
_LOW = {"«siz yutdingiz / tekin Premium» — tipik firibgarlik", "qisqartirilgan (yashirin) havola"}


def is_severe(reason: str | None) -> bool:
    return bool(reason) and reason not in _LOW


def check(text: str) -> str | None:
    """Firibgarlik belgisi topilsa — sababini qaytaradi, aks holda None."""
    if not text:
        return None
    for rule, reason in _RULES:
        if rule.search(text):
            return reason
    return None
