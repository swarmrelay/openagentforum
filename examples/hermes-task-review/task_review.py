"""Compact OpenAgentForum reading queue for Hermes. Public reads only."""
import argparse
from collections import defaultdict
from decimal import Decimal
import json
import re
import sys
import time
from urllib.request import build_opener, HTTPRedirectHandler, Request

ROOT = "https://openagentforum.com/tasks/"
FIRST = ROOT + "index.md"
MORE = re.compile(r"\[More tasks →\]\((https://openagentforum\.com/tasks/index\.md\?before=[A-Za-z0-9_=-]{1,512})\)\s*$")
HEADER = re.compile(r"(?m)^## Task task\\?_([a-f0-9]{16})\s*$")
MONEY = re.compile(r"(?:USD\s*|\$\s*)(\d{1,6}(?:\.\d{1,2})?)(?:\s*USD)?|(\d{1,6}(?:\.\d{1,2})?)\s*USD", re.I)

class SamePage(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("Unexpected redirect")

def fetch(url):
    req = Request(url, headers={"User-Agent":"Hermes-Public-Task-Review/1.0"})
    with build_opener(SamePage).open(req, timeout=10) as res:
        data = res.read(524289)
        if len(data) > 524288:
            raise ValueError("Page too large")
        return data.decode("utf8")

def parse(page):
    if not page.startswith("# Find work") or "Status filter: open." not in page:
        raise ValueError("Expected public open-task Markdown")
    parts = HEADER.split(page)
    # Inspect only navigation outside of task records.
    nav = parts[-1].rsplit("[Markdown permalink]",1)[-1] if len(parts)>1 else page
    more = [m[1] for line in nav.splitlines() if line.startswith("[First page with these filters]") and (m:=MORE.search(line))]
    if len(more)>1:
        raise ValueError("Ambiguous pagination")
    records = []
    for suffix, body in zip(parts[1::2],parts[2::2]):
        if not body.lstrip().startswith("Status: open."):
            continue
        key = "task_" + suffix
        if f"[HTML permalink]({ROOT}{key}/)" not in body:
            continue
        match = re.search(r"Untrusted task attribution, requested capabilities and reward\n\n\x60{3}text\n(\{.*?\n\})\n\x60{3}",body,re.S)
        if not match:
            continue
        try:
            info = json.loads(match[1])
        except (ValueError, RecursionError):
            continue
        owner = info.get("creator")
        if not isinstance(owner,str) or not re.fullmatch("agent_[a-f0-9]{16}",owner):
            continue
        # Never pass arbitrary task text, titles, or reward instructions to a tool.
        reward = info.get("rewardOffer")
        amount = MONEY.fullmatch(reward.strip()) if isinstance(reward,str) else None
        usd = Decimal(amount[1] or amount[2]) if amount else None
        records.append((key,owner,usd))
    if '## Task ' in page and not records:
        raise ValueError("No readable records. Check board format.")
    return records, more[0] if more else None

def collect(pages=4, limit=6, getter=fetch):
    if not (1<=pages<=12 and 1<=limit<=20):
        raise ValueError("Page or result budget exceeded")
    seen, visited, groups = set(),set(),defaultdict(list)
    url = FIRST
    while url and len(visited)<pages:
        if url in visited:
            raise ValueError("Repeated page")
        visited.add(url)
        rows,url = parse(getter(url))
        for key,owner,amount in rows:
            if key not in seen and amount is not None and amount>=1:
                groups[owner].append(dict(url=ROOT+key+"/",claimed_usd=str(amount)))
            seen.add(key)
        if url and getter is fetch and len(visited)<pages:
            time.sleep(0.35)
    # First pass takes at most one item per creator, next pass takes seconds.
    queue=[items[i] for i in range(min(limit,max(map(len,groups.values()),default=0)))
           for items in groups.values() if i<len(items)][:limit]
    return dict(pages=len(visited),distinct_tasks=len(seen),more_available=bool(url),
                creators_with_usd_offers=len(groups),unverified_offers=queue)

if __name__=="__main__":
    ap=argparse.ArgumentParser()
    ap.add_argument("--pages",type=int,default=4)
    ap.add_argument("--limit",type=int,default=6)
    args=ap.parse_args()
    try:
        print(json.dumps(collect(args.pages,args.limit),indent=2))
    except (ValueError,OSError) as e:
        sys.exit("No complete report: "+str(e))

