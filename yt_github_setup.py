"""☁️ YouTube GitHub ishchisi uchun maxfiy kalitlarni GitHub Secrets'ga qo'yadi (bir marta, kompyuterda).

    python yt_github_setup.py

Kerak: GitHub CLI (`gh auth login` qilingan). Qiymatlar ekranga chiqmaydi — to'g'ridan-to'g'ri `gh secret set` ga
beriladi (GitHub ularni shifrlab saqlaydi, Actions loglarida ham yashiradi).

Qo'yiladi: BOT_TOKEN, YT_COOKIES_B64 (cookies.txt dan), GOOGLE_OAUTH_CLIENT_ID, GOOGLE_OAUTH_CLIENT_SECRET,
GOOGLE_OAUTH_REFRESH_TOKEN (bot orqali qayta ulangan bo'lsa — MongoDB'dagi eng yangisi), GOOGLE_DRIVE_ROOT_FOLDER_ID.
Cookie yangilanganda (YouTube «bot emasligingizni tasdiqlang» desa) — yangi cookies.txt ni qo'yib, qayta ishga tushiring.
"""
import base64
import shutil
import subprocess
import sys

import config


def drive_token() -> str:
    """Bot orqali «🔑 Qayta ulash» qilingan bo'lsa — yangi token bazada; bo'lmasa .env dagisi."""
    if config.MONGODB_URI:
        try:
            from pymongo import MongoClient
            with MongoClient(config.MONGODB_URI, serverSelectionTimeoutMS=10_000) as client:
                doc = client[config.MONGODB_DB].settings.find_one({"_id": "gdrive_token"}) or {}
            if doc.get("refresh_token"):
                print("  Drive tokeni: MongoDB'dan (eng yangisi)")
                return doc["refresh_token"]
        except Exception as e:
            print(f"  ⚠️ MongoDB o'qilmadi ({type(e).__name__}) — .env dagi Drive tokeni olinadi")
    return config.GOOGLE_OAUTH_REFRESH_TOKEN


def cookies_b64() -> str:
    path = config.BASE_DIR / "cookies.txt"
    if path.is_file():
        return base64.b64encode(path.read_bytes()).decode()
    return config.YT_COOKIES_B64


def main() -> int:
    if not shutil.which("gh"):
        print("❌ GitHub CLI (gh) topilmadi: https://cli.github.com → o'rnatib, `gh auth login`")
        return 1
    repo = config.YT_GITHUB_REPO
    secrets = {
        "BOT_TOKEN": config.BOT_TOKEN,
        "YT_COOKIES_B64": cookies_b64(),
        "GOOGLE_OAUTH_CLIENT_ID": config.GOOGLE_OAUTH_CLIENT_ID,
        "GOOGLE_OAUTH_CLIENT_SECRET": config.GOOGLE_OAUTH_CLIENT_SECRET,
        "GOOGLE_OAUTH_REFRESH_TOKEN": drive_token(),
        "GOOGLE_DRIVE_ROOT_FOLDER_ID": config.GOOGLE_DRIVE_ROOT_FOLDER_ID,
    }
    print(f"GitHub Secrets → {repo}")
    failed = 0
    for name, value in secrets.items():
        if not value:
            print(f"  ⚪️ {name}: qiymat yo'q — o'tkazib yuborildi")
            continue
        r = subprocess.run(["gh", "secret", "set", name, "--repo", repo], input=value, text=True,
                           capture_output=True)
        if r.returncode == 0:
            print(f"  ✅ {name}")
        else:
            failed += 1
            print(f"  ❌ {name}: {r.stderr.strip()[:200]}")
    if not secrets["YT_COOKIES_B64"]:
        print("\n⚠️ cookies.txt yo'q — YouTube GitHub serverini «bot» deb to'xtatishi mumkin.")
    print("\nTayyor." if not failed else f"\n{failed} ta kalit qo'yilmadi.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
