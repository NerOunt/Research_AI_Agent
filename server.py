from __future__ import annotations

import json
import os
import re
import sys
import time
import uuid
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent
PORT = int(os.getenv("PORT", "8787"))


def load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for raw_line in env_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


load_env()


def json_response(handler: SimpleHTTPRequestHandler, status: int, payload: dict) -> None:
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Access-Control-Allow-Origin", "*")
    handler.send_header("Access-Control-Allow-Methods", "GET,POST,OPTIONS")
    handler.send_header("Access-Control-Allow-Headers", "Content-Type,Authorization")
    handler.send_header("Content-Length", str(len(body)))
    handler.end_headers()
    handler.wfile.write(body)


def http_json(url: str, headers: dict[str, str] | None = None, timeout: int = 25) -> dict:
    req = urllib.request.Request(url, headers=headers or {})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(format_http_error("HTTP GET", url, exc)) from exc


def http_post_json(url: str, payload: dict, headers: dict[str, str], timeout: int = 45) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        raise RuntimeError(format_http_error("HTTP POST", url, exc)) from exc


def format_http_error(action: str, url: str, exc: urllib.error.HTTPError) -> str:
    try:
        body = exc.read().decode("utf-8", errors="replace")
    except Exception:
        body = ""
    host = urllib.parse.urlparse(url).netloc
    detail = clean_text(body)[:700] if body else exc.reason
    if "qdrant" in host and exc.code == 404 and "404 page not found" in detail:
        detail += ". Похоже, QDRANT_URL не является REST endpoint активного Qdrant-кластера. Скопируйте Cluster URL из Qdrant Cloud."
    return f"{action} {host} вернул HTTP {exc.code}: {detail}"


def clean_text(value: str | None) -> str:
    if isinstance(value, (list, dict)):
        value = json.dumps(value, ensure_ascii=False)
    elif value is not None and not isinstance(value, str):
        value = str(value)
    return re.sub(r"\s+", " ", value or "").strip()


def first(value):
    if isinstance(value, list):
        return value[0] if value else ""
    return value or ""


def arxiv_query(query: str) -> str:
    phrases = re.findall(r'"([^"]+)"', query)
    bare = re.sub(r'"[^"]+"', " ", query)
    words = re.findall(r"[A-Za-z][A-Za-z-]{3,}", bare)
    stop = {"and", "or", "not", "with", "from", "into", "system", "systems"}
    terms = phrases[:4] + [word for word in words if word.lower() not in stop][:6]
    if not terms:
        return f'all:"{query[:80]}"'
    return " AND ".join(f'all:"{term}"' if " " in term else f"all:{term}" for term in terms[:8])


def year_filter(item: dict, year_from: str, year_to: str) -> bool:
    if not item.get("year"):
        return True
    try:
        year = int(str(item["year"])[:4])
        return (not year_from or year >= int(year_from)) and (not year_to or year <= int(year_to))
    except ValueError:
        return True


def search_arxiv(query: str, limit: int) -> tuple[list[dict], str]:
    params = urllib.parse.urlencode(
        {
            "search_query": arxiv_query(query),
            "start": 0,
            "max_results": min(limit, 50),
            "sortBy": "relevance",
            "sortOrder": "descending",
        }
    )
    url = f"https://export.arxiv.org/api/query?{params}"
    req = urllib.request.Request(url, headers={"User-Agent": "ems-water-agent/0.1"})
    with urllib.request.urlopen(req, timeout=30) as response:
        root = ET.fromstring(response.read())

    ns = {"a": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
    results = []
    for entry in root.findall("a:entry", ns):
        links = entry.findall("a:link", ns)
        url_link = ""
        pdf_url = ""
        for link in links:
            href = link.attrib.get("href", "")
            if link.attrib.get("title") == "pdf":
                pdf_url = href
            if link.attrib.get("rel") == "alternate":
                url_link = href
        doi_node = entry.find("arxiv:doi", ns)
        authors = ", ".join(clean_text(author.findtext("a:name", default="", namespaces=ns)) for author in entry.findall("a:author", ns))
        published = entry.findtext("a:published", default="", namespaces=ns)
        results.append(
            {
                "source": "arXiv",
                "title": clean_text(entry.findtext("a:title", default="", namespaces=ns)),
                "authors": authors,
                "year": published[:4],
                "doi": clean_text(doi_node.text if doi_node is not None else ""),
                "url": url_link,
                "pdf_url": pdf_url,
                "abstract": clean_text(entry.findtext("a:summary", default="", namespaces=ns)),
                "type": "preprint",
            }
        )
    return results, f"arXiv: {len(results)}"


def search_crossref(query: str, limit: int) -> tuple[list[dict], str]:
    params = urllib.parse.urlencode(
        {
            "query.bibliographic": query,
            "rows": min(limit, 50),
            "select": "DOI,title,author,published-print,published-online,issued,URL,abstract,type,container-title",
        }
    )
    data = http_json(f"https://api.crossref.org/works?{params}", headers={"User-Agent": "ems-water-agent/0.1 (mailto:research@example.local)"})
    items = data.get("message", {}).get("items", [])
    results = []
    for item in items:
        authors = ", ".join(
            clean_text(f"{author.get('given', '')} {author.get('family', '')}")
            for author in item.get("author", [])[:8]
        )
        date_parts = first(item.get("published-print", {}).get("date-parts")) or first(item.get("published-online", {}).get("date-parts")) or first(item.get("issued", {}).get("date-parts"))
        year_value = first(date_parts) if date_parts else ""
        year = str(year_value) if year_value else ""
        abstract = clean_text(re.sub(r"<[^>]+>", " ", item.get("abstract", "")))
        results.append(
            {
                "source": "Crossref",
                "title": clean_text(first(item.get("title"))),
                "authors": authors,
                "year": year,
                "doi": item.get("DOI", ""),
                "url": item.get("URL", ""),
                "abstract": abstract,
                "type": item.get("type", ""),
            }
        )
    return results, f"Crossref: {len(results)}"


def search_openalex(query: str, limit: int) -> tuple[list[dict], str]:
    params = urllib.parse.urlencode({"search": query, "per-page": min(limit, 50), "sort": "relevance_score:desc"})
    data = http_json(f"https://api.openalex.org/works?{params}", headers={"User-Agent": "ems-water-agent/0.1"})
    results = []
    for item in data.get("results", []):
        authors = ", ".join(a.get("author", {}).get("display_name", "") for a in item.get("authorships", [])[:8])
        doi = (item.get("doi") or "").replace("https://doi.org/", "")
        abstract = inverted_index_to_text(item.get("abstract_inverted_index"))
        results.append(
            {
                "source": "OpenAlex",
                "title": clean_text(item.get("display_name", "")),
                "authors": clean_text(authors),
                "year": str(item.get("publication_year") or ""),
                "doi": doi,
                "url": item.get("primary_location", {}).get("landing_page_url") or item.get("id", ""),
                "pdf_url": item.get("primary_location", {}).get("pdf_url") or "",
                "abstract": abstract,
                "type": item.get("type", ""),
            }
        )
    return results, f"OpenAlex: {len(results)}"


def inverted_index_to_text(index: dict | None) -> str:
    if not index:
        return ""
    words: list[tuple[int, str]] = []
    for word, positions in index.items():
        for position in positions:
            words.append((position, word))
    return clean_text(" ".join(word for _, word in sorted(words)))


def search_scopus(query: str, limit: int) -> tuple[list[dict], str]:
    api_key = os.getenv("SCOPUS_API_KEY", "")
    if not api_key:
        return [], "Scopus: нужен SCOPUS_API_KEY"
    params = urllib.parse.urlencode({"query": query, "count": min(limit, 25)})
    data = http_json(
        f"https://api.elsevier.com/content/search/scopus?{params}",
        headers={"X-ELS-APIKey": api_key, "Accept": "application/json"},
    )
    entries = data.get("search-results", {}).get("entry", [])
    results = []
    for item in entries:
        doi = item.get("prism:doi", "")
        results.append(
            {
                "source": "Scopus",
                "title": clean_text(item.get("dc:title", "")),
                "authors": clean_text(item.get("dc:creator", "")),
                "year": (item.get("prism:coverDate", "") or "")[:4],
                "doi": doi,
                "url": item.get("prism:url", "") or (f"https://doi.org/{doi}" if doi else ""),
                "abstract": "",
                "type": item.get("subtypeDescription", ""),
            }
        )
    return results, f"Scopus: {len(results)}"


def search_wos(query: str, limit: int) -> tuple[list[dict], str]:
    api_key = os.getenv("WOS_API_KEY", "")
    if not api_key:
        return [], "Web of Science: нужен WOS_API_KEY"
    params = urllib.parse.urlencode({"db": "WOS", "q": query, "limit": min(limit, 50), "page": 1})
    data = http_json(
        f"https://api.clarivate.com/apis/wos-starter/v1/documents?{params}",
        headers={"X-ApiKey": api_key, "Accept": "application/json"},
    )
    hits = data.get("hits", [])
    results = []
    for item in hits:
        identifiers = item.get("identifiers", {}) or {}
        results.append(
            {
                "source": "Web of Science",
                "title": clean_text(item.get("title", "")),
                "authors": ", ".join(item.get("names", {}).get("authors", [])[:8]) if isinstance(item.get("names"), dict) else "",
                "year": str(item.get("source", {}).get("publishYear", "")) if isinstance(item.get("source"), dict) else "",
                "doi": identifiers.get("doi", ""),
                "url": item.get("links", {}).get("record", "") if isinstance(item.get("links"), dict) else "",
                "abstract": "",
                "type": item.get("types", {}).get("documentType", "") if isinstance(item.get("types"), dict) else "",
            }
        )
    return results, f"Web of Science: {len(results)}"


def yandex_completion(system: str, user: str, temperature: float = 0.2) -> str:
    api_key = os.getenv("YANDEX_API_KEY", "")
    folder_id = os.getenv("YANDEX_FOLDER_ID", "")
    model = os.getenv("YANDEX_GPT_MODEL", "yandexgpt-lite")
    if not api_key or not folder_id:
        return fallback_analysis(user)

    payload = {
        "modelUri": f"gpt://{folder_id}/{model}",
        "completionOptions": {"stream": False, "temperature": temperature, "maxTokens": 4000},
        "messages": [
            {"role": "system", "text": system},
            {"role": "user", "text": user},
        ],
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Api-Key {api_key}",
        "x-folder-id": folder_id,
    }
    data = http_post_json("https://llm.api.cloud.yandex.net/foundationModels/v1/completion", payload, headers)
    alternatives = data.get("result", {}).get("alternatives", [])
    if not alternatives:
        return ""
    return alternatives[0].get("message", {}).get("text", "")


def gemini_completion(system: str, user: str, temperature: float = 0.2) -> str:
    api_key = os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
    model = os.getenv("GEMINI_MODEL", "gemini-2.5-flash").removeprefix("models/")
    if not api_key:
        return fallback_analysis(user)

    payload = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": [{"role": "user", "parts": [{"text": user}]}],
        "generationConfig": {
            "temperature": temperature,
            "maxOutputTokens": int(os.getenv("GEMINI_MAX_OUTPUT_TOKENS", "4096")),
        },
    }
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:generateContent"
    data = http_post_json(url, payload, headers)
    candidates = data.get("candidates", [])
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    return "\n".join(part.get("text", "") for part in parts).strip()


def llm_completion(system: str, user: str, temperature: float = 0.2) -> str:
    provider = os.getenv("LLM_PROVIDER", "").strip().lower()
    if not provider:
        provider = "gemini" if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") else "yandex"
    if provider == "gemini":
        return gemini_completion(system, user, temperature)
    if provider == "yandex":
        return yandex_completion(system, user, temperature)
    raise RuntimeError(f"Unknown LLM_PROVIDER: {provider}")


def yandex_embedding(text: str) -> list[float]:
    api_key = os.getenv("YANDEX_API_KEY", "")
    folder_id = os.getenv("YANDEX_FOLDER_ID", "")
    model = os.getenv("YANDEX_EMBEDDING_MODEL", "text-search-doc/latest")
    if not api_key or not folder_id:
        raise RuntimeError("Для embeddings нужны YANDEX_API_KEY и YANDEX_FOLDER_ID")

    payload = {"modelUri": f"emb://{folder_id}/{model}", "text": text[:8000]}
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Api-Key {api_key}",
        "x-folder-id": folder_id,
    }
    data = http_post_json("https://llm.api.cloud.yandex.net/foundationModels/v1/textEmbedding", payload, headers)
    embedding = data.get("embedding", [])
    if not embedding:
        raise RuntimeError("Yandex embeddings вернул пустой вектор")
    return [float(value) for value in embedding]


def gemini_embedding(text: str) -> list[float]:
    api_key = os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", "")
    model = os.getenv("GEMINI_EMBEDDING_MODEL", "gemini-embedding-001").removeprefix("models/")
    if not api_key:
        raise RuntimeError("Для Gemini embeddings нужен GEMINI_API_KEY")

    payload = {
        "model": f"models/{model}",
        "content": {"parts": [{"text": text[:8000]}]},
        "taskType": "SEMANTIC_SIMILARITY",
    }
    dim = os.getenv("GEMINI_EMBEDDING_DIM", "768").strip()
    if dim:
        payload["outputDimensionality"] = int(dim)
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": api_key,
    }
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{urllib.parse.quote(model)}:embedContent"
    data = http_post_json(url, payload, headers)
    values = data.get("embedding", {}).get("values", [])
    if not values:
        raise RuntimeError("Gemini embeddings вернул пустой вектор")
    return [float(value) for value in values]


def text_embedding(text: str) -> list[float]:
    provider = os.getenv("EMBEDDING_PROVIDER", "").strip().lower()
    if not provider:
        provider = "gemini" if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") else "yandex"
    if provider == "gemini":
        return gemini_embedding(text)
    if provider == "yandex":
        return yandex_embedding(text)
    raise RuntimeError(f"Unknown EMBEDDING_PROVIDER: {provider}")


def qdrant_request(method: str, path: str, payload: dict | None = None, allow_not_found: bool = False) -> dict:
    base_url = os.getenv("QDRANT_URL", "").rstrip("/")
    api_key = os.getenv("QDRANT_API_KEY", "")
    if not base_url or not api_key:
        raise RuntimeError("Для Qdrant нужны QDRANT_URL и QDRANT_API_KEY")
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=data,
        method=method,
        headers={"Content-Type": "application/json", "api-key": api_key},
    )
    try:
        with urllib.request.urlopen(req, timeout=60) as response:
            raw = response.read().decode("utf-8")
            return json.loads(raw) if raw else {}
    except urllib.error.HTTPError as exc:
        if allow_not_found and exc.code == 404:
            return {"not_found": True}
        raise RuntimeError(format_http_error(f"Qdrant {method}", f"{base_url}{path}", exc)) from exc


def ensure_qdrant_collection(collection: str, vector_size: int) -> None:
    existing = qdrant_request("GET", f"/collections/{urllib.parse.quote(collection)}", allow_not_found=True)
    if not existing.get("not_found"):
        return
    qdrant_request(
        "PUT",
        f"/collections/{urllib.parse.quote(collection)}",
        {"vectors": {"size": vector_size, "distance": "Cosine"}},
    )


def index_to_qdrant(papers: list[dict]) -> tuple[int, str]:
    collection = os.getenv("QDRANT_COLLECTION", "")
    if not collection:
        raise RuntimeError("Для Qdrant нужен QDRANT_COLLECTION")
    if not papers:
        return 0, "Нет записей для индексации"

    points = []
    vector_size = 0
    max_papers = int(os.getenv("QDRANT_INDEX_LIMIT", "40"))
    batch_size = int(os.getenv("QDRANT_BATCH_SIZE", "8"))
    selected = papers[:max_papers]
    for index, item in enumerate(selected, start=1):
        text = clean_text(" ".join([item.get("title", ""), item.get("authors", ""), item.get("abstract", ""), item.get("doi", "")]))
        if not text:
            continue
        try:
            vector = text_embedding(text)
        except Exception as exc:
            raise RuntimeError(f"Не удалось получить embedding для записи {index}: {exc}") from exc
        vector_size = len(vector)
        point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, clean_text(item.get("doi") or item.get("url") or item.get("title"))))
        points.append({"id": point_id, "vector": vector, "payload": item})

    if not points:
        return 0, "Не найден текст для индексации"
    ensure_qdrant_collection(collection, vector_size)
    for start in range(0, len(points), batch_size):
        batch = points[start : start + batch_size]
        try:
            qdrant_request("PUT", f"/collections/{urllib.parse.quote(collection)}/points?wait=true", {"points": batch})
        except Exception as exc:
            batch_no = start // batch_size + 1
            raise RuntimeError(f"Qdrant не принял пачку {batch_no} из {len(batch)} записей: {exc}") from exc
    suffix = "" if len(papers) <= max_papers else f" (взяты первые {max_papers} из {len(papers)})"
    return len(points), f"Проиндексировано в Qdrant: {len(points)}{suffix}"


def fallback_analysis(prompt: str) -> str:
    lines = [line for line in prompt.splitlines() if line.strip().startswith("- ")]
    sample = "\n".join(lines[:12])
    return (
        "YandexGPT не настроен, поэтому сформирован локальный черновик.\n\n"
        "Корпус содержит записи по диссоциации/рекомбинации воды, переносу H+/OH-, "
        "концентрационной поляризации и электромембранным системам. Для полноценного обзора "
        "добавьте YANDEX_API_KEY, YANDEX_FOLDER_ID и YANDEX_GPT_MODEL в .env.\n\n"
        f"Первые записи:\n{sample}"
    )


def build_analysis_prompt(query: str, papers: list[dict]) -> str:
    rows = []
    for item in papers[:40]:
        rows.append(
            "- "
            + json.dumps(
                {
                    "title": item.get("title"),
                    "authors": item.get("authors"),
                    "year": item.get("year"),
                    "doi": item.get("doi"),
                    "source": item.get("source"),
                    "abstract": item.get("abstract", "")[:900],
                },
                ensure_ascii=False,
            )
        )
    return (
        f"Исходный запрос: {query}\n\n"
        "Публикации корпуса:\n"
        + "\n".join(rows)
        + "\n\nСделай научный обзор на русском языке. Отдельно выдели: "
        "1) теоретические модели, 2) экспериментальные методы, 3) влияние диссоциации/рекомбинации воды "
        "на перенос в электромембранных системах, 4) что важно перевести/прочитать полностью, "
        "5) пробелы и дальнейший план поиска. Сохрани DOI там, где они есть."
    )


def fallback_analysis(prompt: str) -> str:
    lines = [line for line in prompt.splitlines() if line.strip().startswith("- ")]
    sample = "\n".join(lines[:12])
    return (
        "LLM-провайдер не настроен, поэтому сформирован локальный черновик.\n\n"
        "Корпус содержит записи по диссоциации/рекомбинации воды, переносу H+/OH-, "
        "концентрационной поляризации и электромембранным системам. Для полноценного обзора "
        "добавьте GEMINI_API_KEY в .env.\n\n"
        f"Первые записи:\n{sample}"
    )


def build_analysis_prompt(query: str, papers: list[dict]) -> str:
    rows = []
    for item in papers[:40]:
        rows.append(
            "- "
            + json.dumps(
                {
                    "title": item.get("title"),
                    "authors": item.get("authors"),
                    "year": item.get("year"),
                    "doi": item.get("doi"),
                    "source": item.get("source"),
                    "abstract": item.get("abstract", "")[:900],
                },
                ensure_ascii=False,
            )
        )
    return (
        f"Исходный запрос: {query}\n\n"
        "Публикации корпуса:\n"
        + "\n".join(rows)
        + "\n\nСделай научный обзор на русском языке. Отдельно выдели: "
        "1) теоретические модели, 2) экспериментальные методы, 3) влияние диссоциации/рекомбинации воды "
        "на перенос в электромембранных системах, 4) какие статьи важно перевести или прочитать полностью, "
        "5) пробелы в корпусе и дальнейший план поиска. Сохрани DOI там, где они есть. "
        "Не выдумывай DOI и не утверждай, что статья экспериментальная или теоретическая, если это не видно из данных."
    )


def analysis_system_prompt() -> str:
    return (
        "Ты научный ассистент для обзора литературы по электромембранным системам. "
        "Пиши строго, без выдуманных DOI, различай теоретические и экспериментальные работы, "
        "указывай неопределенность, если данных из аннотации недостаточно. "
        "Ответ должен быть на русском языке."
    )


def build_structured_analysis_prompt(query: str, papers: list[dict]) -> str:
    return (
        build_analysis_prompt(query, papers)
        + "\n\nВерни ответ строго в JSON без markdown-блока и без текста вокруг. "
        "Формат: {\"summary\":\"...\",\"conclusions\":\"...\"}. "
        "Поле summary: 5-7 коротких пунктов о составе корпуса и главных найденных темах. "
        "Поле conclusions: развернутые научные выводы, отдельно теоретические работы, экспериментальные работы, "
        "механизмы влияния диссоциации/рекомбинации воды на перенос, DOI важных статей и что читать полностью. "
        "Тексты в summary и conclusions не должны дублировать друг друга."
    )


def parse_analysis_json(text: str) -> tuple[str, str]:
    raw = text.strip()
    raw = re.sub(r"^\s*```(?:json)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```\s*$", "", raw)
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        match = re.search(r"\{.*\}", raw, flags=re.DOTALL)
        if not match:
            return split_analysis(raw)
        try:
            data = json.loads(match.group(0))
        except json.JSONDecodeError:
            return split_analysis(raw)
    summary = render_analysis_value(data.get("summary", ""))
    conclusions = render_analysis_value(data.get("conclusions", "") or data.get("translation", ""))
    if not summary or not conclusions:
        return split_analysis(raw)
    return summary, conclusions


def render_analysis_value(value) -> str:
    if isinstance(value, list):
        lines = []
        for item in value:
            text = render_analysis_value(item)
            if text:
                lines.append(f"- {text}")
        return "\n".join(lines)
    if isinstance(value, dict):
        lines = []
        for key, item in value.items():
            text = render_analysis_value(item)
            if text:
                lines.append(f"{key}: {text}")
        return "\n".join(lines)
    return clean_text(value)


def build_papers_context(query: str, papers: list[dict]) -> str:
    rows = []
    for item in papers[:40]:
        rows.append(
            "- "
            + json.dumps(
                {
                    "title": item.get("title"),
                    "authors": item.get("authors"),
                    "year": item.get("year"),
                    "doi": item.get("doi"),
                    "source": item.get("source"),
                    "abstract": item.get("abstract", "")[:900],
                },
                ensure_ascii=False,
            )
        )
    return f"Исходный запрос: {query}\n\nНайденные статьи:\n" + "\n".join(rows)


def build_summary_prompt(query: str, papers: list[dict]) -> str:
    return (
        build_papers_context(query, papers)
        + "\n\nСделай только краткий саммариз найденных статей на русском языке. "
        "Не возвращай JSON, не используй markdown-блоки с кодом. "
        "Формат: 5-7 коротких пунктов, каждый пункт начинается с '- '. "
        "Пиши о составе найденных статей, основных темах, годах, авторах и типах работ. "
        "Не делай развернутые научные выводы здесь."
    )


def build_conclusions_prompt(query: str, papers: list[dict]) -> str:
    return (
        build_papers_context(query, papers)
        + "\n\nСделай только научные выводы по найденным статьям на русском языке. "
        "Не возвращай JSON, не используй markdown-блоки с кодом и не повторяй саммариз. "
        "Используй такие разделы: 'Теоретические работы:', 'Экспериментальные работы:', "
        "'Влияние диссоциации/рекомбинации воды:', 'Что читать полностью:', 'Пробелы поиска:'. "
        "Внутри разделов используй короткие пункты '- '. Сохраняй DOI, где они есть. "
        "Если по аннотации нельзя понять тип работы, прямо напиши, что данных недостаточно."
    )


def strip_code_fences(text: str) -> str:
    raw = (text or "").strip()
    raw = re.sub(r"^\s*```(?:json|text|markdown)?\s*", "", raw, flags=re.IGNORECASE)
    raw = re.sub(r"\s*```\s*$", "", raw)
    return raw.strip()


class Handler(SimpleHTTPRequestHandler):
    def end_headers(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        super().end_headers()

    def do_OPTIONS(self) -> None:
        json_response(self, 204, {})

    def do_GET(self) -> None:
        if self.path.startswith("/api/config"):
            llm_provider = os.getenv("LLM_PROVIDER", "").strip().lower()
            if not llm_provider:
                llm_provider = "gemini" if os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY") else "yandex"
            payload = {
                "frontend_backend_url": os.getenv("VITE_BACKEND_URL", ""),
                "llm_provider": llm_provider,
                "llm_ready": bool(
                    (llm_provider == "gemini" and (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")))
                    or (llm_provider == "yandex" and os.getenv("YANDEX_API_KEY") and os.getenv("YANDEX_FOLDER_ID"))
                ),
                "gemini_ready": bool(os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")),
                "yandex_ready": bool(os.getenv("YANDEX_API_KEY") and os.getenv("YANDEX_FOLDER_ID")),
                "qdrant_ready": bool(os.getenv("QDRANT_URL") and os.getenv("QDRANT_API_KEY") and os.getenv("QDRANT_COLLECTION")),
                "scopus_ready": bool(os.getenv("SCOPUS_API_KEY")),
                "wos_ready": bool(os.getenv("WOS_API_KEY")),
            }
            json_response(self, 200, payload)
            return
        if self.path.startswith("/api/qdrant/status"):
            self.handle_qdrant_status()
            return
        return super().do_GET()

    def do_POST(self) -> None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8") if length else "{}"
            payload = json.loads(body or "{}")
            if self.path == "/api/search":
                self.handle_search(payload)
                return
            if self.path == "/api/analyze":
                self.handle_analyze(payload)
                return
            if self.path == "/api/index":
                self.handle_index(payload)
                return
            json_response(self, 404, {"error": "Unknown endpoint"})
        except Exception as exc:
            json_response(self, 500, {"error": str(exc)})

    def handle_search(self, payload: dict) -> None:
        query = clean_text(payload.get("query", ""))
        sources = set(payload.get("sources") or [])
        limit = int(payload.get("limit") or 25)
        year_from = str(payload.get("year_from") or "")
        year_to = str(payload.get("year_to") or "")
        if not query:
            json_response(self, 400, {"error": "Empty query"})
            return

        connectors = {
            "arxiv": search_arxiv,
            "crossref": search_crossref,
            "openalex": search_openalex,
            "scopus": search_scopus,
            "wos": search_wos,
        }
        results: list[dict] = []
        messages: list[str] = []
        for name, connector in connectors.items():
            if name not in sources:
                continue
            try:
                found, message = connector(query, limit)
                results.extend(item for item in found if year_filter(item, year_from, year_to))
                messages.append(message)
                time.sleep(0.15)
            except urllib.error.HTTPError as exc:
                messages.append(f"{name}: HTTP {exc.code}")
            except urllib.error.URLError as exc:
                messages.append(f"{name}: сеть недоступна ({exc.reason})")
            except Exception as exc:
                messages.append(f"{name}: {exc}")

        if "elibrary" in sources:
            messages.append("eLIBRARY: добавляйте записи вручную или подключите локальный экспорт RIS/BibTeX")

        json_response(self, 200, {"results": dedupe(results), "messages": messages})

    def handle_index(self, payload: dict) -> None:
        papers = payload.get("papers") or []
        try:
            count, message = index_to_qdrant(papers)
            json_response(self, 200, {"indexed_count": count, "message": message})
        except Exception as exc:
            json_response(self, 400, {"error": str(exc)})

    def handle_analyze(self, payload: dict) -> None:
        papers = payload.get("papers") or []
        if not papers:
            json_response(self, 400, {"error": "No papers to analyze"})
            return
        query = clean_text(payload.get("query", ""))
        summary = strip_code_fences(llm_completion(analysis_system_prompt(), build_summary_prompt(query, papers)))
        conclusions = strip_code_fences(llm_completion(analysis_system_prompt(), build_conclusions_prompt(query, papers)))
        json_response(self, 200, {"summary": summary, "translation": conclusions})

    def handle_qdrant_status(self) -> None:
        collection = os.getenv("QDRANT_COLLECTION", "")
        if not collection:
            json_response(self, 400, {"error": "QDRANT_COLLECTION is empty"})
            return
        try:
            encoded = urllib.parse.quote(collection)
            info = qdrant_request("GET", f"/collections/{encoded}")
            sample = qdrant_request(
                "POST",
                f"/collections/{encoded}/points/scroll",
                {"limit": 5, "with_payload": True, "with_vector": False},
            )
            json_response(
                self,
                200,
                {
                    "collection": collection,
                    "points_count": info.get("result", {}).get("points_count"),
                    "vectors_count": info.get("result", {}).get("vectors_count"),
                    "sample": sample.get("result", {}).get("points", []),
                },
            )
        except Exception as exc:
            json_response(self, 400, {"error": str(exc)})


def dedupe(items: list[dict]) -> list[dict]:
    seen = set()
    out = []
    for item in items:
        key = clean_text(item.get("doi") or item.get("url") or item.get("title")).lower()
        if not key or key in seen:
            continue
        seen.add(key)
        out.append(item)
    return out


def split_analysis(text: str) -> tuple[str, str]:
    if not text:
        return "", ""
    parts = text.split("\n\n", 2)
    if len(parts) >= 2:
        return parts[0], "\n\n".join(parts[1:])
    return text, text


def main() -> None:
    os.chdir(ROOT)
    server = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    print(f"EMS Water Research Agent: http://127.0.0.1:{PORT}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped")
        sys.exit(0)


if __name__ == "__main__":
    main()
