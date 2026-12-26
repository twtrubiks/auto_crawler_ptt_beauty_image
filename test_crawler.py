"""crawler.py / cli.py 的單元測試（不連網路、不連 DB）。

執行方式：
    pip install pytest
    python3 -m pytest
"""
import os

import pytest
import requests
from bs4 import BeautifulSoup
from click.testing import CliRunner

import cli
from crawler import ArticleInfo, CrawlerError, Download, PttSpider, _build_session

WINDOWS_FORBIDDEN = r'\/:*?"<>|.'


class FakeResponse:
    """crawler_info 只會用到 res.text 與 res.url。"""

    def __init__(self, text: str) -> None:
        self.text = text
        self.url = "https://www.ptt.cc/bbs/beauty/index3999.html"


def _r_ent(nrec: str, title: str, author: str = "alice") -> str:
    return (
        '<div class="r-ent">'
        f'<div class="nrec"><span>{nrec}</span></div>'
        f'<div class="title"><a href="/bbs/Beauty/M.1.A.AAA.html">{title}</a></div>'
        f'<div class="meta"><div class="author">{author}</div></div>'
        "</div>"
    )


def _article(title: str, rate: int, img_urls: list[str]) -> ArticleInfo:
    article = ArticleInfo(title=title, author="alice", url="/bbs/x", rate=rate)
    article.img_urls = img_urls
    return article


def _crawler_info(html: str, push_rate: int) -> list[ArticleInfo]:
    return PttSpider.crawler_info(FakeResponse(html), push_rate)  # type: ignore[arg-type]


# ---------- PttSpider.image_url ----------

@pytest.mark.parametrize(
    ("link", "expected"),
    [
        ("https://imgur.com/a/abc123", []),  # 相簿不抓
        ("https://imgur.com/gallery/abc123", []),  # gallery 不抓
        ("https://i.imgur.com/abc.gif", []),  # gif 不抓
        ("https://i.imgur.com/abc.jpg", ["https://i.imgur.com/abc.jpg"]),
        ("https://i.imgur.com/abc.png", ["https://i.imgur.com/abc.png"]),
        ("https://i.imgur.com/abc.jpeg", ["https://i.imgur.com/abc.jpeg"]),
        # 沒有副檔名的 imgur 網址補上 .jpg
        ("https://imgur.com/abc", ["https://imgur.com/abc.jpg"]),
        ("https://example.com/page", []),  # 非圖片網址
        ("https://i.imgur.com/abc.JPG", ["https://i.imgur.com/abc.JPG"]),  # 大寫副檔名
        ("https://i.imgur.com/abc.GIF", []),
        ("https://i.webyore.com/abc.webp", ["https://i.webyore.com/abc.webp"]),
        # 帶 query 的圖片網址不能變成 abc.png?1.jpg
        ("https://i.imgur.com/abc.png?1", ["https://i.imgur.com/abc.png?1"]),
        ("https://example.com/?url=abc.jpg", ["https://example.com/?url=abc.jpg"]),
        ("https://imgur.com/abc?x=1", ["https://imgur.com/abc.jpg"]),
        ("https://i.imgur.com/abc.mp4", []),  # 影片不是圖片
        ("https://imgur.com/", []),
        ("https://example.com/imgur", []),  # 網址含 imgur 字樣但不是 imgur
    ],
)
def test_image_url(link: str, expected: list[str]) -> None:
    assert PttSpider.image_url(link) == expected


# ---------- PttSpider.get_max_page ----------

def test_get_max_page() -> None:
    assert PttSpider.get_max_page("/bbs/Beauty/index3942.html") == 3943


# ---------- ArticleInfo.remove_special_char ----------

@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ('[正妹] 測試: "標題"?', "[正妹] 測試 標題"),
        ("普通標題", "普通標題"),
        ("結尾空白   ", "結尾空白"),
    ],
)
def test_remove_special_char(value: str, expected: str) -> None:
    assert ArticleInfo.remove_special_char(value, WINDOWS_FORBIDDEN) == expected


# ---------- PttSpider.crawler_info ----------

def test_crawler_info_filters_by_push_rate() -> None:
    html = _r_ent("25", "[正妹] 高推文") + _r_ent("5", "[正妹] 低推文") + _r_ent("", "[正妹] 無推文")
    articles = _crawler_info(html, push_rate=10)
    assert [a.title for a in articles] == ["[正妹] 高推文"]
    assert articles[0].rate == 25
    assert isinstance(articles[0].rate, int)
    assert articles[0].author == "alice"
    assert articles[0].url == "/bbs/Beauty/M.1.A.AAA.html"


def test_crawler_info_bao_is_100() -> None:
    articles = _crawler_info(_r_ent("爆", "[正妹] 爆文"), push_rate=100)
    assert len(articles) == 1
    assert articles[0].rate == 100


def test_crawler_info_boo_articles_excluded() -> None:
    # X2＝-2、XX＝-10，低於門檻且不應讓解析炸掉
    html = _r_ent("X2", "[黑特] 噓文") + _r_ent("XX", "[黑特] 噓爆文") + _r_ent("30", "[正妹] 正常文")
    articles = _crawler_info(html, push_rate=0)
    assert [a.title for a in articles] == ["[正妹] 正常文"]


def test_crawler_info_skips_announcement_and_deleted() -> None:
    deleted = (
        '<div class="r-ent">'
        '<div class="nrec"></div>'
        '<div class="title"> (本文已被刪除) [bob] </div>'
        '<div class="meta"><div class="author">-</div></div>'
        "</div>"
    )
    html = _r_ent("50", "[公告] 板規") + deleted + _r_ent("50", "[正妹] 正常文")
    articles = _crawler_info(html, push_rate=10)
    assert [a.title for a in articles] == ["[正妹] 正常文"]


# ---------- ArticleInfo.data_process ----------

def test_data_process_returns_all_images(tmp_path) -> None:
    out = str(tmp_path / "out")
    articles = [_article("標題A", 20, ["https://i.imgur.com/a.jpg", "https://i.imgur.com/b.jpg"])]
    result = ArticleInfo.data_process(articles, out)
    assert [url for url, _ in result] == ["https://i.imgur.com/a.jpg", "https://i.imgur.com/b.jpg"]
    assert os.path.isdir(result[0][1])


def test_data_process_existing_dir_not_skipped(tmp_path) -> None:
    # 迴歸測試：資料夾已存在（或同批 title+rate 相同）時不能無聲丟圖
    out = str(tmp_path / "out")
    articles = [_article("撞名標題", 20, ["https://i.imgur.com/a.jpg"])]
    first = ArticleInfo.data_process(articles, out)
    second = ArticleInfo.data_process(articles, out)
    assert first == second
    assert len(second) == 1


def test_data_process_skips_articles_without_images(tmp_path) -> None:
    assert ArticleInfo.data_process([_article("沒圖", 20, [])], str(tmp_path / "out")) == []


def test_data_process_zero_rate_has_own_folder(tmp_path) -> None:
    # 迴歸測試：推文數 0 的文章也要有自己的子資料夾，不能全部倒在根目錄
    out = str(tmp_path / "out")
    result = ArticleInfo.data_process([_article("零推文", 0, ["https://i.imgur.com/a.jpg"])], out)
    assert result == [("https://i.imgur.com/a.jpg", os.path.join(out, "零推文_0"))]


# ---------- PttSpider.parser_index ----------

def _index_pages(prev_href: str | None, pages: int) -> list[str]:
    href = f' href="{prev_href}"' if prev_href else ""
    spider = PttSpider(board="beauty", parser_page=pages)
    spider._soup = BeautifulSoup(
        '<a class="btn wide" href="/bbs/Beauty/index1.html">最舊</a>'
        f'<a class="btn wide"{href}>上頁</a>',
        "html.parser",
    )
    return [url.rsplit("/", 1)[-1] for url in spider.parser_index()]


@pytest.mark.parametrize(
    ("prev_href", "pages", "expected"),
    [
        ("/bbs/Beauty/index3942.html", 2, ["index3942.html", "index3943.html"]),
        # 頁數超過看板總頁數時，不能產生 index0.html / index-1.html
        ("/bbs/Beauty/index1.html", 4, ["index1.html", "index2.html"]),
        # 只有一頁的看板，「上頁」沒有 href
        (None, 2, ["index1.html"]),
    ],
)
def test_parser_index(prev_href: str | None, pages: int, expected: list[str]) -> None:
    assert _index_pages(prev_href, pages) == expected


def test_parser_index_unknown_layout() -> None:
    spider = PttSpider(board="beauty")
    spider._soup = BeautifulSoup("<html></html>", "html.parser")
    with pytest.raises(CrawlerError):
        spider.parser_index()


def test_empty_board_raises() -> None:
    with pytest.raises(CrawlerError):
        PttSpider(board="").check_board()


# ---------- 網路異常 ----------

class FakeSession:
    """依網址回傳 Response，或丟出指定的例外。"""

    def __init__(self, routes: dict[str, requests.Response | Exception]) -> None:
        self.routes = routes

    def get(self, url: str, **kwargs) -> requests.Response:
        result = self.routes[url]
        if isinstance(result, Exception):
            raise result
        result.url = result.url or url
        return result


def _response(
    content: bytes, content_type: str = "image/jpeg", status: int = 200, url: str = ""
) -> requests.Response:
    res = requests.Response()
    res.status_code = status
    res._content = content
    res.headers["Content-Type"] = content_type
    res.url = url
    return res


def test_analyze_articles_one_failure_does_not_abort(monkeypatch) -> None:
    # 迴歸測試：單篇傳到一半斷線（ChunkedEncodingError）不能讓整批爬蟲中斷
    head = PttSpider.ptt_head
    monkeypatch.setattr(
        PttSpider,
        "rs",
        FakeSession(
            {
                f"{head}/bad": requests.exceptions.ChunkedEncodingError("broken"),
                f"{head}/good": _response(
                    b'<a href="https://i.imgur.com/a.jpg" rel="nofollow">x</a>', "text/html"
                ),
            }
        ),
    )
    spider = PttSpider(board="beauty")
    spider._articles = [
        ArticleInfo(title="bad", url="/bad", rate=20),
        ArticleInfo(title="good", url="/good", rate=20),
    ]
    spider.analyze_articles()
    spider.crawler_img_urls()
    assert [a.img_urls for a in spider.info] == [[], ["https://i.imgur.com/a.jpg"]]


def test_retry_after_is_capped() -> None:
    # 伺服器回 Retry-After: 3600 時不能真的睡一小時
    assert _build_session().get_adapter("https://").max_retries.retry_after_max <= 60


# ---------- Download ----------

@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://i.imgur.com/abc.jpg", "abc.jpg"),
        ("https://i.imgur.com/abc.png?1", "abc.png"),
        ("https://i.ibb.co/4nD8GdbC/1.jpg", "4nD8GdbC_1.jpg"),
        ("https://i.ibb.co/MDjcsxrK/1.jpg", "MDjcsxrK_1.jpg"),
        ("https://example.com/?url=x/abc.jpg", "?url=x_abc.jpg"),
    ],
)
def test_file_name(url: str, expected: str) -> None:
    assert Download.file_name(url) == expected


def test_file_name_length_limit() -> None:
    name = Download.file_name(f"https://example.com/{'a' * 400}/s1600/1.jpg")
    assert len(name) <= 255
    assert name.endswith("_s1600_1.jpg")


def test_download_same_basename_not_overwritten(tmp_path, monkeypatch) -> None:
    # 迴歸測試：i.ibb.co/<hash>/1.jpg 檔名都一樣，不能互相覆蓋
    urls = ["https://i.ibb.co/aaa/1.jpg", "https://i.ibb.co/bbb/1.jpg"]
    monkeypatch.setattr(Download, "rs", FakeSession({u: _response(u.encode()) for u in urls}))
    downloader = Download([])
    assert all(downloader.download((url, str(tmp_path))) for url in urls)
    assert {p.read_bytes().decode() for p in tmp_path.iterdir()} == set(urls)


@pytest.mark.parametrize(
    "result",
    [
        _response(b"", status=404),
        requests.exceptions.ChunkedEncodingError("broken"),
        requests.exceptions.TooManyRedirects("loop"),
        # imgur 已刪除的圖會轉址到 removed.png，狀態碼仍是 200
        _response(b"removed", "image/png", url="https://i.imgur.com/removed.png"),
        _response(b"<html></html>", "text/html; charset=utf-8"),
    ],
    ids=["404", "truncated", "redirect-loop", "imgur-removed", "html"],
)
def test_download_failure_leaves_no_file(tmp_path, monkeypatch, result) -> None:
    url = "https://i.imgur.com/a.jpg"
    monkeypatch.setattr(Download, "rs", FakeSession({url: result}))
    assert Download([]).download((url, str(tmp_path))) is False
    assert list(tmp_path.iterdir()) == []


# ---------- CLI ----------

def test_run_downloads_reports_failures(tmp_path, monkeypatch, capsys) -> None:
    ok, bad = "https://i.imgur.com/ok.jpg", "https://i.imgur.com/bad.jpg"
    monkeypatch.setattr(
        Download, "rs", FakeSession({ok: _response(b"img"), bad: _response(b"", status=404)})
    )
    cli._run_downloads([(ok, str(tmp_path)), (bad, str(tmp_path))], workers=2, delay=0)
    assert "成功 1 張，失敗 1 張" in capsys.readouterr().out


@pytest.mark.parametrize(
    "args",
    [
        ["clean", "--days", "-1", "--yes"],  # 負數會讓 cutoff 落在未來，把資料全刪光
        ["crawl", "--timeout", "0"],
        ["download", "--workers", "0"],
        ["download", "--limit", "-1"],
        ["fetch", "--delay", "-1"],
    ],
)
def test_cli_rejects_invalid_numbers(args: list[str], monkeypatch) -> None:
    def _fail(*_args, **_kwargs):
        raise AssertionError("參數驗證應該先擋下來")

    monkeypatch.setattr(cli, "_make_sessionmaker", _fail)
    monkeypatch.setattr(cli, "PttSpider", _fail)
    result = CliRunner().invoke(cli.cli, args)
    assert result.exit_code == 2
    assert "Invalid value" in result.output
