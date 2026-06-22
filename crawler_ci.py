# -*- coding: utf-8 -*-
"""
SKKU 공지사항 크롤러 — GitHub Actions CI 전용
Windows 알림·로컬 HTML 생성 코드 없이 notices.json만 갱신한다.
"""

import json
import re
import sys
import time
import argparse
from datetime import datetime
from pathlib import Path

import requests
from bs4 import BeautifulSoup

BASE_URL  = "https://www.skku.edu/skku/campus/skk_comm/notice01.do"
DATA_FILE = Path(__file__).parent / "notices.json"
HEADERS   = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                  "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
}

# ── 기본 키워드 (사용자가 사이트에서 직접 입력하므로 여기선 빈 목록) ──
# GitHub Actions 크롤러는 키워드 매칭 없이 전체 공지만 수집한다.
KEYWORD_GROUPS: dict = {}


def normalize(text: str) -> str:
    return re.sub(r"\s+", "", text or "").lower()


def match_keywords(title: str, dept: str):
    if not KEYWORD_GROUPS:
        return []
    haystack = normalize(title) + " " + normalize(dept)
    matched = []
    for label, patterns in KEYWORD_GROUPS.items():
        for p in patterns:
            if normalize(p) in haystack:
                matched.append(label)
                break
    return matched


def fetch_page(offset: int = 0, limit: int = 10):
    params = {"mode": "list", "articleLimit": limit, "article.offset": offset}
    resp = requests.get(BASE_URL, params=params, headers=HEADERS, timeout=15)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    return BeautifulSoup(resp.text, "html.parser")


def fetch_detail_html(article_no: str):
    params  = {"mode": "view", "articleNo": article_no}
    headers = {**HEADERS, "Referer": BASE_URL}
    resp    = requests.get(BASE_URL, params=params, headers=headers, timeout=15)
    resp.raise_for_status()
    resp.encoding = resp.apparent_encoding or "utf-8"
    return BeautifulSoup(resp.text, "html.parser")


def strip_board_ui_noise(text: str) -> str:
    marker = "게시글 내용"
    idx = text.find(marker)
    if idx != -1:
        return text[idx + len(marker):].strip()
    noise_lines = {"SNS 공유 :", "전체다운로드", "게시글 내용"}
    lines = text.split("\n")
    cleaned = [
        l for l in lines
        if l.strip() not in noise_lines
        and not re.match(r"^첨부파일\s*\(\s*\d+\s*\)?$", l.strip())
    ]
    return "\n".join(cleaned).strip()


def extract_body_text(soup: BeautifulSoup) -> str:
    table = soup.select_one("table.board_view")
    if table:
        trs = table.find_all("tr")
        if len(trs) >= 2:
            body_td = trs[1].find("td")
            if body_td:
                text = body_td.get_text("\n", strip=True)
                text = strip_board_ui_noise(text)
                if len(text) > 20:
                    return text
    for sel in [".bbs-view-content", ".board-view-content", ".view-content",
                ".bbs_content", "#bbsContent", ".cont_area", "article"]:
        el = soup.select_one(sel)
        if el:
            text = el.get_text("\n", strip=True)
            if len(text) > 20:
                return text
    return ""


def parse_arrow_sections(body_text: str) -> dict:
    result  = {"target": "", "period": "", "method": "", "contact": "", "etc": ""}
    sections = re.split(r"\n?▶\s*", body_text)
    if len(sections) <= 1:
        return result
    key_map = {
        "target":  ["대상", "참가대상", "참여대상", "지원대상", "모집대상"],
        "period":  ["일정", "기간", "신청기간", "모집기간", "접수기간", "운영기간"],
        "method":  ["신청", "신청방법", "참가방법", "접수방법", "참여방법"],
        "contact": ["문의", "문의처"],
    }
    for sec in sections[1:]:
        lines = [l.strip() for l in sec.split("\n") if l.strip()]
        if not lines:
            continue
        heading_compact = re.sub(r"\s+", "", lines[0])
        body_lines = lines[1:]
        matched_key = None
        for key, names in key_map.items():
            if any(heading_compact.startswith(n) for n in names):
                matched_key = key
                break
        if not matched_key:
            continue
        cleaned = [re.sub(r"^-\s*", "", l) for l in body_lines]
        value = " / ".join(cleaned[:5])
        result[matched_key] = (result[matched_key] + " / " + value).lstrip(" / ") if result[matched_key] else value
    return result


def summarize(body_text: str, title: str = "", max_chars_each: int = 110) -> dict:
    result = {"overview": "", "target": "", "period": "", "method": "", "contact": "", "etc": ""}
    if not body_text:
        return result
    flat = re.sub(r"[ \t]+", " ", body_text).strip()
    arrow_result = parse_arrow_sections(flat)
    for key, value in arrow_result.items():
        if value:
            result[key] = value if len(value) <= max_chars_each * 3 else value[:max_chars_each * 3].rstrip() + "..."
    label_patterns = {
        "target":  r"(?:신청\s*)?대상\s*[:：]\s*(.+)",
        "period":  r"(?:신청|모집|접수|운영)?\s*(?:기간|일정)\s*[:：]\s*(.+)",
        "method":  r"(?:신청|참가|접수)\s*방법\s*[:：]\s*(.+)",
        "contact": r"문의(?:사항)?\s*[:：]\s*(.+)",
    }
    for key, pattern in label_patterns.items():
        if result[key]:
            continue
        m = re.search(pattern, flat)
        if m:
            value = re.split(r"\n", m.group(1).strip())[0].strip()
            result[key] = value[:max_chars_each].rstrip() + "..." if len(value) > max_chars_each else value
    sentences = [s.strip() for s in re.split(r"(?<=[.!?。])\s+|\n+", flat) if len(s.strip()) > 4]
    for key, words in {"target": ["대상"], "period": ["기간","일정","마감","까지"],
                        "method": ["방법","신청은","접수는","온라인"], "contact": ["문의"]}.items():
        if result[key]:
            continue
        for s in sentences:
            if any(w in s for w in words):
                result[key] = s[:max_chars_each].rstrip() + "..." if len(s) > max_chars_each else s
                break
    used = {result[k] for k in ("target","period","method","contact") if result[k]}
    greeting_pats = [r"^안녕하세요",r"^반갑습니다",r"감사합니다\.?$",r"바랍니다\.?$",
                     r"^귀하의",r"^항상",r"많은\s*관심",r"건강하시",r"기원합니다\.?$"]
    candidates = [s for s in sentences if s not in used
                  and not any(s.startswith(p) for p in ("대상","기간","방법","문의"))
                  and not any(re.search(p,s) for p in greeting_pats) and len(s) >= 8]
    if candidates:
        announce_verbs = ["모집합니다","모집을 안내","개최합니다","안내합니다","안내드립니다",
                          "공고합니다","시행합니다","신청을 받습니다","접수합니다","진행합니다"]
        content_signals = ["통해","활용하여","활용한","위한","목표로","배우는","체험하는",
                           "경험하는","다루는","기반으로","구현","제작","설계","분석","탐구"]
        title_kws = set(re.findall(r"[가-힣A-Za-z0-9]{2,}", title)) if title else set()
        def score(s):
            v  = -sum(3 for av in announce_verbs if av in s)
            v += sum(2 for cs in content_signals if cs in s)
            v += sum(0.5 for kw in title_kws if kw in s and len(kw) >= 2)
            if len(s) < 20: v -= 2
            return v
        best = max(candidates, key=lambda s: (score(s), -sentences.index(s)))
        result["overview"] = best[:max_chars_each+20].rstrip()+"..." if len(best)>max_chars_each+20 else best
    elif title:
        result["overview"] = title
    return result


def attach_summary(item: dict):
    try:
        soup = fetch_detail_html(item["articleNo"])
        body = extract_body_text(soup)
        item["summary"] = summarize(body, title=item.get("title",""))
    except requests.RequestException as e:
        print(f"  [경고] 상세 페이지 실패 (articleNo={item['articleNo']}): {e}", file=sys.stderr)
        item["summary"] = {"overview":"","target":"","period":"","method":"","contact":"","etc":""}


def parse_list(soup: BeautifulSoup):
    items = []
    rows = soup.select("ul.board-list > li") or soup.select(".bbs-list li") or soup.select("li")
    for row in rows:
        link_el = row.select_one("a[href*='mode=view']")
        if not link_el:
            continue
        href = link_el.get("href","")
        m    = re.search(r"articleNo=(\d+)", href)
        article_no = m.group(1) if m else None
        if not article_no:
            continue
        full_text = link_el.get_text(" ", strip=True)
        cat_m     = re.match(r"^\[(.*?)\]\s*(.*)$", full_text)
        category  = cat_m.group(1) if cat_m else "일반"
        title     = cat_m.group(2) if cat_m else full_text
        is_new    = bool(row.select_one(".new")) or "NEW" in row.get_text()
        meta_text = row.get_text(" ", strip=True)
        dept_m    = re.search(r"No\.\d+\s*(\S+)", meta_text)
        dept      = dept_m.group(1) if dept_m else ""
        date_m    = re.search(r"(20\d{2}-\d{2}-\d{2})", meta_text)
        date      = date_m.group(1) if date_m else ""
        view_m    = re.search(r"조회수\s*([\d,]+)", meta_text)
        views     = view_m.group(1) if view_m else "0"
        url       = f"{BASE_URL}?mode=view&articleNo={article_no}"
        matched   = match_keywords(title, dept)
        items.append({
            "articleNo": article_no, "category": category, "title": title,
            "dept": dept, "date": date, "views": views, "isNew": is_new,
            "url": url, "matchedKeywords": matched, "isPriority": len(matched) > 0,
        })
    return items


def crawl(max_pages: int = 5, page_size: int = 10):
    all_items = []
    for page in range(max_pages):
        try:
            soup  = fetch_page(offset=page * page_size, limit=page_size)
            items = parse_list(soup)
            if not items:
                break
            all_items.extend(items)
        except requests.RequestException as e:
            print(f"[경고] 페이지 {page} 실패: {e}", file=sys.stderr)
            break
    return all_items


def enrich_priority_summaries(items):
    priority = [it for it in items if it["isPriority"]]
    for i, it in enumerate(priority, 1):
        print(f"  [{i}/{len(priority)}] 요약: {it['title'][:30]}...")
        attach_summary(it)
        time.sleep(0.5)


def load_existing():
    if DATA_FILE.exists():
        try:
            return json.loads(DATA_FILE.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return None
    return None


def save(items):
    existing     = load_existing()
    existing_nos = {n["articleNo"] for n in (existing["notices"] if existing else [])}
    new_count    = sum(1 for it in items if it["articleNo"] not in existing_nos)

    grouped = {}
    for it in [it for it in items if not it["isPriority"]]:
        grouped.setdefault(it["category"], []).append(it)

    payload = {
        "lastChecked":    datetime.utcnow().isoformat(timespec="seconds") + "Z",
        "newSinceLastRun": new_count,
        "keywordGroups":  list(KEYWORD_GROUPS.keys()),
        "priorityNotices": [it for it in items if it["isPriority"]],
        "groupedOthers":  grouped,
        "notices":        items,
    }
    DATA_FILE.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return new_count


def run_once():
    print(f"[{datetime.utcnow():%Y-%m-%d %H:%M:%S}Z] 크롤링 시작...")
    items = crawl()
    if not items:
        print("  => 항목 없음. 셀렉터 점검 필요.", file=sys.stderr)
        sys.exit(1)
    enrich_priority_summaries(items)
    new_count      = save(items)
    priority_count = sum(1 for it in items if it["isPriority"])
    print(f"  => 총 {len(items)}건 / 키워드 매칭 {priority_count}건 / 신규 {new_count}건")
    print(f"  => 저장: {DATA_FILE}")


if __name__ == "__main__":
    run_once()
