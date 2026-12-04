import os
import json
import urllib.request
import urllib.parse
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone

GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "")
SAM_API_KEY = os.environ.get("SAM_GOV_API_KEY", "")
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK_URL", "")
DATA_FILE = "data/alerts.json"

RSS_FEEDS = [
    ("USAFRICOM", "https://africom.mil"),
    ("DVIDS", "https://dvidshub.net"),
    ("U.S. Army", "https://army.mil"),
    ("Google News", "https://google.com")
]

SAM_KEYWORDS = ["telemedicine", "austere", "expeditionary medical", "field hospital", "MEDEVAC"]

def fetch_rss():
    items = []
    headers = {"User-Agent": "Mozilla/5.0"}
    for source, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=15) as resp:
                xml_data = resp.read()
            root = ET.fromstring(xml_data)
            for item in root.findall(".//item")[:15]:
                title = item.findtext("title") or ""
                link = item.findtext("link") or ""
                pub_date = item.findtext("pubDate") or datetime.now(timezone.utc).strftime("%Y-%m-%d")
                desc = item.findtext("description") or ""
                items.append({
                    "id": link,
                    "title": title.strip(),
                    "source": source,
                    "date": pub_date[:16],
                    "link": link.strip(),
                    "raw_text": f"{title} - {desc[:400]}"
                })
        except Exception as e:
            print(f"RSS error for {source}: {e}")
    return items

def fetch_sam():
    if not SAM_API_KEY:
        return []
    items = []
    posted_from = (datetime.now(timezone.utc) - timedelta(days=7)).strftime("%m/%d/%Y")
    posted_to = datetime.now(timezone.utc).strftime("%m/%d/%Y")
    
    for kw in SAM_KEYWORDS:
        params = urllib.parse.urlencode({
            "api_key": SAM_API_KEY,
            "q": kw,
            "postedFrom": posted_from,
            "postedTo": posted_to,
            "limit": 10
        })
        url = f"https://sam.gov?{params}"
        try:
            req = urllib.request.Request(url, headers={"Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode())
            for opp in data.get("opportunitiesData", []):
                notice_id = opp.get("noticeId", "")
                link = f"https://sam.gov{notice_id}/view"
                title = opp.get("title", "Untitled SAM Notice")
                items.append({
                    "id": link,
                    "title": title,
                    "source": "SAM.gov",
                    "date": opp.get("postedDate", "")[:10],
                    "link": link,
                    "raw_text": f"SAM.gov Contract Opportunity: {title} | Agency: {opp.get('fullParentPathName', '')}"
                })
        except Exception as e:
            print(f"SAM.gov error for {kw}: {e}")
    return items

def score_with_gemini(item):
    if not GEMINI_API_KEY:
        return None
    prompt = f"""
    You are a U.S. Army medical intelligence analyst supporting an AFRICOM austere medical ecosystem project (Golden Hour / Prolonged Casualty Care, deployable 'hospital in a box' clinics, and virtual telemedicine).
    Evaluate this item:
    Source: {item['source']}
    Title: {item['title']}
    Details: {item['raw_text']}

    Return ONLY valid JSON with these exact keys:
    - "score": integer 1-10 for relevance to austere military medicine, telehealth, DoD medical contracting, or AFRICOM medical readiness.
    - "category": strictly one of "R&D & Telehealth", "Africa Theater", or "DoD Contracting".
    - "bullets": array of 2 concise strings explaining why it matters (if score < 6, return empty array []).
    """
    url = f"https://googleapis.com{GEMINI_API_KEY}"
    payload = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"responseMimeType": "application/json"}
    }
    try:
        req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            result = json.loads(resp.read().decode())
        text = result["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except Exception as e:
        print(f"Gemini error: {e}")
        return None

def send_discord_alert(high_priority_items):
    if not DISCORD_WEBHOOK or not high_priority_items:
        return
    lines = ["**🚨 AFRICOM Austere MedIntel — High Priority Alerts (Score 8+)**\n"]
    for item in high_priority_items:
        lines.append(f"• **[{item['score']}/10] {item['title']}** ({item['source']})\n  {item['link']}")
    payload = {"content": "\n".join(lines)[:1950]}
    try:
        req = urllib.request.Request(
            DISCORD_WEBHOOK,
            data=json.dumps(payload).encode(),
            headers={"Content-Type": "application/json", "User-Agent": "MedIntelBot/1.0"}
        )
        urllib.request.urlopen(req, timeout=10)
    except Exception as e:
        print(f"Discord error: {e}")

def main():
    if os.path.exists(DATA_FILE):
        with open(DATA_FILE, "r") as f:
            existing = json.load(f)
    else:
        existing = {"alerts": []}

    seen_ids = {a["id"] for a in existing.get("alerts", [])}
    candidates = fetch_rss() + fetch_sam()
    
    new_alerts = []
    high_priority = []

    for item in candidates:
        if item["id"] in seen_ids:
            continue
        seen_ids.add(item["id"])
        analysis = score_with_gemini(item)
        if analysis and analysis.get("score", 0) >= 6:
            alert_obj = {
                "id": item["id"],
                "title": item["title"],
                "source": item["source"],
                "date": item["date"],
                "link": item["link"],
                "score": analysis["score"],
                "category": analysis.get("category", "Africa Theater"),
                "bullets": analysis.get("bullets", [])[:2]
            }
            new_alerts.append(alert_obj)
            if alert_obj["score"] >= 8:
                high_priority.append(alert_obj)

    combined = (new_alerts + existing.get("alerts", []))[:100]
    output = {
        "last_updated": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "alerts": combined
    }

    os.makedirs("data", exist_ok=True)
    with open(DATA_FILE, "w") as f:
        json.dump(output, f, indent=2)

    send_discord_alert(high_priority)
    print(f"Done. Added {len(new_alerts)} new relevant alerts.")

if __name__ == "__main__":
    main()
