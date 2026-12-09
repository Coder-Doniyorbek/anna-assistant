"""📞 Telegram qo'ng'irog'i bilan «jiringlatish» (budilnik uchun).

Telegram botlari qo'ng'iroq qila olmaydi. Shuning uchun 2-akkaunt (/tglogin2) asosiy akkauntingizga oddiy
Telegram qo'ng'irog'ini boshlaydi: telefoningiz haqiqiy qo'ng'iroqdek jiringlaydi. Ovoz ulanmaydi —
bir necha soniyadan keyin qo'ng'iroq o'zi tugatiladi. Uyg'onganingizni botdagi «✅ Uyg'ondim» tugmasi bildiradi.

Shart: 2-akkaunt asosiy akkauntga qo'ng'iroq qila olishi kerak (Maxfiylik → Qo'ng'iroqlar: «Hamma» yoki
2-akkaunt kontaktlaringizda bo'lsin).
"""
import asyncio
import hashlib
import logging
import secrets

from telethon import TelegramClient, functions, types

log = logging.getLogger("tg_call")
RING_SECONDS = 45


def _protocol() -> types.PhoneCallProtocol:
    return types.PhoneCallProtocol(min_layer=65, max_layer=92, udp_p2p=True, udp_reflector=True,
                                   library_versions=["2.4.4", "4.0.0"])


async def _g_a_hash(client: TelegramClient) -> bytes:
    """Diffie-Hellman g_a xeshi (Telegram qo'ng'iroq boshlash uchun talab qiladi)."""
    dh = await client(functions.messages.GetDhConfigRequest(version=0, random_length=256))
    p = int.from_bytes(dh.p, "big")
    a = int.from_bytes(secrets.token_bytes(256), "big") % (p - 2) + 1
    g_a = pow(dh.g, a, p).to_bytes(256, "big")
    return hashlib.sha256(g_a).digest()


async def ring(client: TelegramClient, target, seconds: int = RING_SECONDS) -> None:
    """target (user id, @username yoki entity) ga qo'ng'iroq qiladi va `seconds` dan keyin tugatadi."""
    user = await client.get_input_entity(target)
    res = await client(functions.phone.RequestCallRequest(
        user_id=user, random_id=secrets.randbelow(2**31 - 1), g_a_hash=await _g_a_hash(client),
        protocol=_protocol(), video=False))
    call = res.phone_call
    log.info("Budilnik qo'ng'irog'i boshlandi")
    try:
        await asyncio.sleep(seconds)
    finally:
        try:
            await client(functions.phone.DiscardCallRequest(
                peer=types.InputPhoneCall(id=call.id, access_hash=call.access_hash),
                duration=0, reason=types.PhoneCallDiscardReasonHangup(), connection_id=0))
        except Exception as e:   # egasi rad etgan / javob bergan bo'lsa — qo'ng'iroq allaqachon tugagan
            log.debug("Qo'ng'iroq tugatildi (%s)", type(e).__name__)
