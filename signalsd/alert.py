import httpx


def telegram(token: str, chat: str, text: str) -> bool:
    if not token or not chat:
        return False
    try:
        r = httpx.post(
            f"https://api.telegram.org/bot{token}/sendMessage",
            timeout=20,
            data={"chat_id": chat, "text": text[:4000], "disable_web_page_preview": "true"},
        )
    except httpx.HTTPError:  # network trouble = not sent; the caller retries on the next poll
        return False
    return r.status_code == 200


def format_signal(f, d) -> str:
    arrow = {"positive": "▲", "negative": "▼", "mixed": "◆", "neutral": "•"}[d["direction"]]
    return (
        f"{arrow} {f['ticker']} 8-K · materiality {d['materiality']}/5 · {d['event_type']}\n{d['summary']}\n{f['url']}"
    )
