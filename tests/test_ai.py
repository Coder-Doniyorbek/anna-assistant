"""ai: suhbat bosqichi va takroriy salomni olib tashlash."""
import ai


def U(t):
    return {"role": "user", "content": t}


def A(t):
    return {"role": "assistant", "content": t}


def test_stage_first_reply():
    ongoing, note = ai._stage([U("salom")])
    assert not ongoing and "birinchi javob" in note


def test_stage_ongoing():
    ongoing, note = ai._stage([U("salom"), A("Assalomu alaykum! Men Anna."), U("2*2 nechi?")])
    assert ongoing and "DAVOM" in note


def test_stage_owner_message_is_not_anna_reply():
    ongoing, _ = ai._stage([A(f"{ai.OWNER_WROTE_PREFIX} keyinroq yozaman"), U("xo'p")])
    assert not ongoing


def test_strip_repeat_greeting():
    h = [U("salom"), A("Assalomu alaykum! Men Anna."), U("2*2 nechi?")]
    assert ai._strip_repeat_greeting("Assalomu alaykum! 2*2 = 4.", h) == "2*2 = 4."
    assert ai._strip_repeat_greeting("Salom, Ali! javob 4.", h) == "Javob 4."
    assert ai._strip_repeat_greeting("Здравствуйте! Ответ 4.", h) == "Ответ 4."
    assert ai._strip_repeat_greeting("2*2 = 4.", h) == "2*2 = 4."
    assert ai._strip_repeat_greeting("Salom!", h) == "Salom!"  # bo'sh qolmasin
    assert ai._strip_repeat_greeting("Salomatligingiz yaxshimi?", h) == "Salomatligingiz yaxshimi?"


def test_greeting_kept_when_user_greets_again():
    h = [U("salom"), A("Assalomu alaykum! Men Anna."), U("[ovozli xabar] Assalomu alaykum, yaxshimisiz")]
    assert ai._strip_repeat_greeting("Va alaykum assalom! Rahmat.", h) == "Va alaykum assalom! Rahmat."


def test_image_refusal_is_not_a_description():
    assert ai._REFUSAL.search("Kechirasiz, lekin bu turdagi tasvirlarni ta'riflay olmayman.")
    assert ai._REFUSAL.search("I'm sorry, I can't help with that.")
    assert not ai._REFUSAL.search("Rasmda qorli maydonda oq avtomobil yonida yigit turibdi.")


def test_parse_json_tolerates_fences_and_chatter():
    assert ai.parse_json('{"reply": "ok"}') == {"reply": "ok"}
    assert ai.parse_json('```json\n{"reply": "ok"}\n```') == {"reply": "ok"}
    assert ai.parse_json('Mana javob:\n{"reply": "ok", "spam": false}\nTayyor.') == {"reply": "ok", "spam": False}
    assert ai.parse_json("[1, 2]") == {}


def test_parse_json_without_object_raises():
    import pytest
    with pytest.raises(ValueError):
        ai.parse_json("kechirasiz, javob bera olmayman")


def test_transcript_marks_roles():
    text = ai._transcript([U("salom"), A("Assalomu alaykum! Men Anna."),
                           A(f"{ai.OWNER_WROTE_PREFIX} keyinroq yozaman"), U("xo'p")])
    assert "Suhbatdosh: salom" in text and "(sen): Assalomu alaykum" in text
    assert f"\n{ai.OWNER_WROTE_PREFIX} keyinroq yozaman" in text and text.rstrip().endswith("javob yoz.")


def test_generate_goes_through_claude(monkeypatch):
    import asyncio
    seen = {}

    async def fake_claude(system, prompt, image=None, tools=None):
        seen["system"], seen["prompt"] = system, prompt
        return '{"reply": "2*2 = 4.", "summary": "hisob", "urgent": false, "call_owner": false, "reply_to": 0}', 77

    monkeypatch.setattr(ai, "_claude_complete", fake_claude)
    res = asyncio.run(ai.generate([U("2*2 nechi?")]))
    assert res["reply"] == "2*2 = 4." and res["tokens"] == 77 and not res["urgent"]
    assert "FAQAT bitta JSON" in seen["system"] and "Suhbatdosh: 2*2 nechi?" in seen["prompt"]
