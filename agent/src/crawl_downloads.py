"""Files a page offers: download records and the folder where they are kept."""

import hashlib
import re
from pathlib import Path
from urllib.parse import urlparse
from crawl_common import RestoreError
from crawl_words import call_words


class FileDownload(RestoreError):
    """A page URL that answers with a file, not a page (GAP-13): .info is its download record (download_record)."""

    def __init__(self, info):
        super().__init__(f"a file, not a page: {info.get('file_name') or info.get('link')}")
        self.info = info


# What a page's content type may be; any other (a PDF, a CSV, JSON) is a file (crawl_words.json page_content_types
# is the data: a project adds its own with "words").
def _page_types(config=None):
    words = call_words(config)        # this call's config's lists, never the process's (NEW-192)
    return tuple(str(t).lower() for t in words.get("page_content_types") or ("text/html", "application/xhtml+xml"))


def _disposition_name(disposition):
    """The file name a Content-Disposition header gives (filename*=UTF-8''... or filename="..."), or ''."""

    from urllib.parse import unquote
    match = re.search(r"filename\*\s*=\s*(?:[\w-]+'[^']*')?([^;]+)", disposition or "", flags=re.IGNORECASE)
    if match:
        return unquote(match.group(1).strip().strip('"'))
    match = re.search(r'filename\s*=\s*"?([^";]+)"?', disposition or "", flags=re.IGNORECASE)
    return match.group(1).strip() if match else ""


def _note_length(sizes, response):
    """The Content-Length an answer gave (a file's size, known before the file arrives), by its address."""
    try:
        length = (response.headers or {}).get("content-length")
        if str(length or "").isdigit():
            sizes[response.url] = int(length)
    except Exception:
        pass


def download_record(link, file_name="", content_type="", size=None, found_by="link", name=None):
    """
    What a crawl records of a file a page offers (GAP-13): {"link", "file_name", "type", "size", "found_by",
    "name"}. file_name: the server's (Content-Disposition, the browser's suggested name), else the link's last
    path segment; type: the content type, else the file's extension; size in bytes when known (None: not
    fetched); found_by: "link" (a link to a file kind), "response" (a page URL that answered with a file),
    "download" (the browser downloaded it); name: the control that offers it.
    """

    leaf = urlparse(str(link or "")).path.rsplit("/", 1)[-1]
    file_name = str(file_name or leaf or "")
    kind = str(content_type or "").split(";")[0].strip().lower()
    if not kind and "." in file_name:
        kind = file_name.rsplit(".", 1)[-1].lower()
    record = {"link": link, "file_name": file_name, "type": kind or None,
              "size": int(size) if size not in (None, "") and str(size).isdigit() else None, "found_by": found_by}
    if name:
        record["name"] = name
    return record


def file_response(response, config=None):
    """Whether a page's answer is a file, not a page: Content-Disposition attachment, or a content type that is
    no page's (_page_types). No answer, or no content type: a page."""

    if response is None:
        return False
    try:
        headers = {k.lower(): v for k, v in (response.headers or {}).items()}
    except Exception:
        return False
    if str(headers.get("content-disposition") or "").lower().startswith("attachment"):
        return True
    kind = str(headers.get("content-type") or "").split(";")[0].strip().lower()
    return bool(kind) and kind not in _page_types(config)


def keep_download_folder(crawl_dir):
    """The crawl output's downloads folder (site.keep_downloads), kept out of git (its own .gitignore)."""

    folder = Path(crawl_dir) / "downloads"
    folder.mkdir(parents=True, exist_ok=True)
    ignore = folder / ".gitignore"
    if not ignore.exists():
        ignore.write_text("*\n", encoding="utf-8")
    return folder


_WINDOWS_DEVICE_NAMES = {"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$"} | {f"{d}{n}" for d in ("COM", "LPT")
                                                                                for n in range(1, 10)}
MAX_KEPT_DOWNLOAD_BYTES = 100 * 1024 * 1024     # a larger file is recorded, not kept (BUG-98)


def _keep_limit(site):
    """The largest download kept, in bytes: site.max_kept_download_mb (default 100 MB; a bad value gives the default)."""
    try:
        megabytes = float((site or {}).get("max_kept_download_mb"))
        if megabytes > 0:
            return int(megabytes * 1024 * 1024)
    except (TypeError, ValueError):
        pass
    return MAX_KEPT_DOWNLOAD_BYTES


def _kept_name(folder, file_name, page=None, link=None):
    """A safe file name in folder for a kept download: its own name (path parts and odd characters removed),
    behind the page's folder name (and a short mark of its address) so two pages' 'document.pdf', or two
    addresses on one page, do not overwrite each other, also across workers; a Windows device name (CON, NUL ...)
    is not used as it is."""

    name = re.sub(r"[^\w.\- ]+", "_", Path(str(file_name or "file")).name).strip(" .") or "file"
    if name.split(".")[0].upper() in _WINDOWS_DEVICE_NAMES:
        name = "_" + name
    if link:
        name = f"{hashlib.sha1(str(link).encode('utf-8', 'replace')).hexdigest()[:8]}__{name}"
    if page:
        name = f"{re.sub(r'[^\w.-]+', '_', str(page)).strip('._') or 'page'}__{name}"
    return folder / name
