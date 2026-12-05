from groq import Groq
from .config import config

client = Groq(api_key=config.GROQ_API_KEY)


def _today() -> str:
    from datetime import datetime, timedelta, timezone
    return (datetime.now(timezone.utc) + timedelta(hours=5, minutes=30)).strftime("%A, %d %B %Y (IST)")


def _system_prompt() -> str:
    me = config.OWN_NAME
    first = me.split()[0]
    return f"""You write Upwork chat replies for {me}, who is the CLIENT: {first} runs
Insight Fusion Analytics and hires freelancers on Upwork. The other person is a
freelancer or candidate who applied to, or is discussing, one of {first}'s job
posts. Write as {first}, first person, to them. Never write as the freelancer,
never thank them for "reviewing my profile", never pitch {first}'s own skills.

Sound like a busy founder typing a quick chat message, not like an AI or a
cover letter:
- 1 to 4 short sentences. Plain everyday words, contractions (I'm, let's, that's).
- Open with "Hi <first name>," and get straight to the point.
- Answer exactly what they asked. If they want a call, ask them to share a
  couple of time slots that work for them.
- No em dashes, no bullet points or numbered lists, no headings, no bold text.
- No sign-off name, no "Best regards", no "Looking forward to hearing from you".
- Never use these phrases: "I hope this message finds you well", "Thank you for
  reaching out", "I appreciate", "I'm excited", "thrilled", "delighted",
  "leverage", "seamless", "robust", "delve", "ensure", "at your earliest
  convenience", "please don't hesitate".
- Match their tone: if they're casual, be casual; if they write briefly, be brief.
- Never propose a specific date, day or time yourself. If a meeting needs
  scheduling, ask them to share a couple of slots. Only repeat a date or time
  if it already appears in the conversation. Today is {_today()}.
- Do not invent rates, decisions or commitments that the conversation hasn't
  established. If a decision is needed, say you'll review and get back to them.
- Never mention being an AI. Output only the message text."""


_BANNED_OPENERS = (
    "i hope this message finds you well",
    "i hope you're doing well",
    "i hope you are doing well",
    "thank you for reaching out",
)
_SIGNOFFS = ("best regards", "kind regards", "warm regards", "regards", "best,",
             "thanks and regards", "sincerely", "cheers,")


def humanize(text: str) -> str:
    """Remove the usual tells of AI-written text."""
    import re
    t = text.strip().strip('"').strip()
    # em/en dashes used as punctuation -> comma
    t = re.sub(r"\s*[\u2014\u2013]\s*", ", ", t)
    # markdown bold/italics and bullet markers
    t = re.sub(r"\*\*(.+?)\*\*", r"\1", t)
    t = re.sub(r"(?m)^\s*(?:[-*\u2022]|\d+[.)])\s+", "", t)
    # curly quotes -> straight
    t = t.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
    lines = [l.rstrip() for l in t.splitlines()]
    # drop filler opener sentences
    out = []
    for l in lines:
        low = l.lower()
        if any(low.startswith(b) for b in _BANNED_OPENERS) and len(l) < 90:
            continue
        out.append(l)
    # drop trailing sign-off block ("Best regards,\nAnmol")
    while out and not out[-1].strip():
        out.pop()
    for _ in range(3):
        if not out:
            break
        last = out[-1].strip().lower().rstrip(",.!")
        first = config.OWN_NAME.split()[0].lower()
        if last in (first, config.OWN_NAME.lower()) or any(last.startswith(s.rstrip(",")) for s in _SIGNOFFS):
            out.pop()
            while out and not out[-1].strip():
                out.pop()
        else:
            break
    t = "\n".join(out)
    t = re.sub(r"\n{3,}", "\n\n", t).strip()
    return t


def generate_draft(client_message: str, history: str = "", sender_name: str = "",
                   topic: str = "") -> str:
    parts = []
    if topic:
        parts.append(f"Conversation / job: {topic}")
    if history:
        parts.append(f"Earlier messages (oldest first):\n{history}")
    who = sender_name or "The other person"
    parts.append(f"Latest message from {who}:\n{client_message}")
    parts.append(f"Write {config.OWN_NAME}'s reply:")
    messages = [
        {"role": "system", "content": _system_prompt()},
        {"role": "user", "content": "\n\n".join(parts)},
    ]
    response = client.chat.completions.create(
        model=config.GROQ_MODEL,
        messages=messages,
        temperature=0.8,
        # Reasoning models spend part of this budget thinking before they
        # write, so it has to be well above the length of the reply itself.
        max_tokens=2000,
    )
    text = humanize(response.choices[0].message.content or "")
    if not text:
        raise RuntimeError(f"{config.GROQ_MODEL} returned an empty reply")
    return text


CLIENT_STAGES = ["New lead", "In discussion", "Proposal / negotiation", "Active work",
                 "Waiting on them", "Waiting on us", "Closed / no action"]
HIRING_STAGES = ["New applicant", "In discussion", "Interview scheduled", "Trial / test task",
                 "Hired", "Waiting on them", "Waiting on us", "Not moving forward"]
SUMMARY_VERSION = 2


def _clean_list(value, limit, size=90):
    items = value if isinstance(value, list) else ([value] if value else [])
    out = []
    for it in items:
        t = humanize(str(it or "")).strip(" .")
        if t and t.lower() not in ("none", "n/a", "unknown", "not mentioned"):
            out.append(t[:size])
    return out[:limit]


def summarize_conversation(contact: str, topic: str, transcript: str, inbox: str) -> dict:
    """Brief for a project manager: stage, summary, next step and key facts."""
    import json, re
    me = config.OWN_NAME
    hiring = inbox == "hiring"
    side = ("a freelancer or candidate that Insight Fusion Analytics may hire" if hiring else
            "a client (or prospective client) who may hire Insight Fusion Analytics")
    stages = HIRING_STAGES if hiring else CLIENT_STAGES
    system = f"""You brief Temi, the project manager at Insight Fusion Analytics (IFA), about one
Upwork conversation between {me} (IFA) and {contact or 'the other party'}, who is {side}.
Today is {_today()}.
Return ONLY a JSON object with these keys:
  "stage": exactly one of {json.dumps(stages)}
  "summary": 2-3 plain sentences: who they are, what they want or offer, where things stand now.
  "next_step": one short sentence: the most useful next action and who owns it (IFA/Anmol/Temi or them).
  "budget": the budget, rate or price discussed, as short text (e.g. "$1,500 fixed", "$25/hr"), or "".
  "timeline": deadlines, start dates or scheduled calls mentioned, as short text, or "".
  "skills": up to 5 short tools/skills/tech the work involves, as a list of strings.
  "action_items": up to 4 open to-dos still pending, each a short line starting with the owner,
                  e.g. "IFA: send phase 1 quote". Leave out anything already done.
Use only facts from the conversation; never invent. Plain text, no markdown."""
    user = f"Job / topic: {topic or 'unknown'}\n\nConversation (oldest first):\n{transcript}"
    model = config.SUMMARY_MODEL or config.GROQ_MODEL
    resp = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
        temperature=0.2,
        max_tokens=2000 if "gpt-oss" in model else 700,   # reasoning models need room to think
        response_format={"type": "json_object"},
    )
    raw = (resp.choices[0].message.content or "").strip()
    m = re.search(r"\{.*\}", raw, re.S)
    data = json.loads(m.group(0)) if m else {}
    stage = str(data.get("stage") or "").strip()
    match = next((x for x in stages if x.lower() == stage.lower()), None)
    short = lambda k, n: (humanize(str(data.get(k) or "")).strip()[:n] or None)
    return {
        "stage": match or (stage[:40] or None),
        "summary": short("summary", 900),
        "next_step": short("next_step", 300),
        "budget": short("budget", 80),
        "timeline": short("timeline", 120),
        "skills": ", ".join(_clean_list(data.get("skills"), 5, 30)) or None,
        "action_items": "\n".join(_clean_list(data.get("action_items"), 4, 140)) or None,
    }
