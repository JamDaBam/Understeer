"""Getting one file from a fixed address, against a local HTTP server on
127.0.0.1: nothing goes to the internet."""
import http.client
import http.server
import io
import json
import socket
import threading
import time
import urllib.error
import urllib.request

import pytest

from understeer import community, fetch, updates

BODY = b'{"ok": true}'


class Server:
    """A local server; answer(handler) answers each request."""

    def __init__(self):
        server = self
        self.requests = []
        self.answered = threading.Event()   # an answer has ended, also broken off
        self.answer = lambda h: h.send_body(BODY)

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                server.requests.append((self.path, dict(self.headers)))
                try:
                    server.answer(self)
                finally:
                    server.answered.set()

            def send_body(self, body, status=200, length=True):
                self.send_response(status)
                if length:
                    self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        class Quiet(http.server.ThreadingHTTPServer):
            def handle_error(self, request, client_address):
                pass                # a client that hung up early, on purpose

        self.httpd = Quiet(("127.0.0.1", 0), Handler)
        # server_close() waits for the answers then: none closes its socket
        # later, while another test counts the open files
        self.httpd.daemon_threads = False
        threading.Thread(target=self.httpd.serve_forever, args=(0.02,),
                         daemon=True).start()
        self.address = f"127.0.0.1:{self.httpd.server_port}"
        self.url = f"http://{self.address}/file.json"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def server():
    s = Server()
    yield s
    s.close()


def get(url, limit=1000, timeout=5, deadline=10):
    return fetch.get(url, "application/json", limit, timeout, deadline)


def kind(url, **kwargs):
    with pytest.raises(fetch.Error) as e:
        get(url, **kwargs)
    return e.value.kind


def test_get(server):
    assert get(server.url) == BODY
    (path, headers), = server.requests
    assert path == "/file.json"
    assert headers["User-Agent"] == "Understeer"
    assert headers["Accept"] == "application/json"
    assert not {"Cookie", "Authorization"} & set(headers)


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_redirect_is_not_followed(server, status):
    def redirect(h):
        h.send_response(status)
        h.send_header("Location", "https://example.org/evil.json")
        h.send_header("Content-Length", "0")
        h.end_headers()
    server.answer = redirect
    assert kind(server.url) == "redirect"
    assert len(server.requests) == 1          # nothing else was asked


def test_redirect_to_the_same_server_is_not_followed(server):
    def redirect(h):
        if h.path == "/file.json":
            h.send_response(302)
            h.send_header("Location", "/other.json")
            h.end_headers()
        else:
            h.send_body(BODY)
    server.answer = redirect
    assert kind(server.url) == "redirect"
    assert [p for p, _h in server.requests] == ["/file.json"]


@pytest.mark.parametrize("status", [201, 203, 204, 206, 404, 403, 500, 503])
def test_only_200_counts(server, status):
    server.answer = lambda h: h.send_body(BODY if status != 204 else b"", status)
    with pytest.raises(fetch.Error) as e:
        get(server.url)
    assert (e.value.kind, e.value.code) == ("http", status)


def test_another_final_address_counts_as_an_error(monkeypatch):
    class Answer:
        status, headers = 200, {}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def geturl(self):
            return "https://example.org/other.json"

        def read1(self, size):
            return BODY

    class Opener:
        def open(self, req, timeout):
            return Answer()

    monkeypatch.setattr(fetch, "_opener", Opener)
    with pytest.raises(fetch.Error) as e:
        get("https://example.org/file.json")
    assert e.value.kind == "http"


def test_too_big_as_announced(server):
    server.answer = lambda h: h.send_body(b"x" * 2000)
    assert kind(server.url, limit=1000) == "too_big"


def test_too_big_without_announcing_it(server):
    def unannounced(h):
        h.send_response(200)
        h.end_headers()
        h.wfile.write(b"x" * 200_000)
    server.answer = unannounced
    assert kind(server.url, limit=1000) == "too_big"


def test_exactly_the_limit(server):
    server.answer = lambda h: h.send_body(b"x" * 1000)
    assert get(server.url, limit=1000) == b"x" * 1000


def test_timeout(server):
    server.answer = lambda h: (time.sleep(1.5), h.send_body(BODY))
    assert kind(server.url, timeout=0.3) == "timeout"


TRICKLE = 15            # bytes, one each 0.2 s: 3 s in all
DEADLINE = 0.5


def trickle_body(header=None):
    def answer(h):
        h.send_response(200)
        if header:
            h.send_header(*header)
        h.end_headers()
        for _i in range(TRICKLE):
            h.wfile.write(b" ")
            h.wfile.flush()
            time.sleep(0.2)
    return answer


def chunked_trickle(h):
    h.send_response(200)
    h.send_header("Transfer-Encoding", "chunked")
    h.end_headers()
    for _i in range(TRICKLE):
        h.wfile.write(b"1\r\n \r\n")
        h.wfile.flush()
        time.sleep(0.2)
    h.wfile.write(b"0\r\n\r\n")


@pytest.mark.parametrize("answer", [
    trickle_body(), trickle_body(("Content-Length", str(TRICKLE))),
    chunked_trickle,
], ids=["no length", "with length", "chunked"])
def test_a_trickling_body_stops_at_the_deadline(server, answer):
    """Not after the whole 3 s: each read of the socket comes back."""
    server.answer = answer
    start = time.monotonic()
    assert kind(server.url, timeout=1, deadline=DEADLINE) == "timeout"
    assert time.monotonic() - start < DEADLINE + 0.6
    # the server notices that nobody listens any more and its thread ends
    assert server.answered.wait(5)


def test_trickling_headers_are_not_stopped_by_the_deadline(server):
    """A known limit: the deadline is checked while the body is read, not
    while the headers come; they are bound by the timeout of each read
    only. The request still fails, once they are all there."""
    def slow_headers(h):
        h.wfile.write(b"HTTP/1.1 200 OK\r\n")
        for _i in range(10):
            h.wfile.write(b"X-Slow: 1\r\n")
            h.wfile.flush()
            time.sleep(0.2)
        h.wfile.write(b"Content-Length: 2\r\n\r\n{}")
    server.answer = slow_headers
    start = time.monotonic()
    assert kind(server.url, timeout=1, deadline=DEADLINE) == "timeout"
    assert time.monotonic() - start > 1.5          # all headers were waited for
    assert server.answered.wait(5)


def test_a_slow_but_timely_answer_is_read(server):
    server.answer = trickle_body(("Content-Length", str(TRICKLE)))
    assert get(server.url, timeout=1, deadline=10) == b" " * TRICKLE


def test_chunked_answer(server):
    def chunked(h):
        h.send_response(200)
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        h.wfile.write(b"5\r\n{\"a\":\r\n2\r\n1}\r\n0\r\n\r\n")
    server.answer = chunked
    assert get(server.url) == b'{"a":1}'


def test_too_big_while_chunked(server):
    def chunked(h):
        h.send_response(200)
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        for _i in range(50):
            h.wfile.write(b"64\r\n" + b"x" * 100 + b"\r\n")
        h.wfile.write(b"0\r\n\r\n")
    server.answer = chunked
    assert kind(server.url, limit=1000) == "too_big"


def test_an_answer_that_ends_early(server):
    """Fewer bytes than announced: the connection broke, not a file."""
    def short(h):
        h.send_response(200)
        h.send_header("Content-Length", "100")
        h.end_headers()
        h.wfile.write(b'{"a": 1}')
        h.close_connection = True
    server.answer = short
    assert kind(server.url) == "offline"


def test_nobody_answers():
    with socket.socket() as s:                # a port nobody listens on
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    assert kind(f"http://127.0.0.1:{port}/file.json") == "offline"


def test_tls_fails(server):
    """HTTPS to a server that speaks no TLS: an error, never the answer."""
    assert kind(f"https://{server.address}/file.json") == "offline"


def test_tls_certificate_is_checked():
    import ssl
    import urllib.request
    https = [h for h in fetch._opener().handlers
             if isinstance(h, urllib.request.HTTPSHandler)]
    assert https
    context = https[0]._context      # None, or Python's default context
    if context is not None:
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


# -- both callers use it, each for its own fixed address ----------------------

def test_community_asks_its_catalog(monkeypatch):
    asked = []
    monkeypatch.setattr(fetch, "get", lambda *a: asked.append(a) or b"x")
    assert community.download() == b"x"
    assert asked == [(community.CATALOG_URL, "application/json",
                      community.library.MAX_CATALOG_BYTES, community.TIMEOUT,
                      community.DEADLINE)]


@pytest.mark.parametrize("error_kind", ["offline", "timeout", "http",
                                        "redirect", "too_big"])
def test_community_keeps_its_kinds_of_error(monkeypatch, error_kind):
    def fail(*a):
        raise fetch.Error(error_kind, "x", 404 if error_kind == "http" else None)
    monkeypatch.setattr(fetch, "get", fail)
    with pytest.raises(community.Error) as e:
        community.download()
    assert e.value.kind == error_kind
    assert e.value.code == (404 if error_kind == "http" else None)


def test_beta_discovery_asks_github(monkeypatch):
    asked = []
    monkeypatch.setattr(fetch, "get", lambda *a: asked.append(a) or b"[]")
    assert updates.fetch_beta("2.3.3") is None
    assert asked == [(updates.BETAS_URL, "application/vnd.github+json",
                      updates.MAX_BETAS_ANSWER, 10, updates.BETAS_DEADLINE)]


@pytest.mark.parametrize("error_kind", ["offline", "timeout", "http",
                                        "redirect", "too_big"])
def test_beta_discovery_turns_errors_into_its_own(monkeypatch, error_kind):
    def fail(*a):
        raise fetch.Error(error_kind, "x")
    monkeypatch.setattr(fetch, "get", fail)
    with pytest.raises(updates.Error):
        updates.fetch_beta("2.3.3")


def test_the_stable_look_uses_it(monkeypatch):
    """The stable update check asks exactly LATEST_URL through fetch.get()
    (so no redirect is followed), with its own limit and deadline."""
    seen = []

    def get(url, accept, limit, timeout, deadline):
        seen.append((url, accept, limit, timeout, deadline))
        return json.dumps({"tag_name": "v9.0.0", "prerelease": False,
                           "draft": False}).encode()
    monkeypatch.setattr(fetch, "get", get)

    def refuse(*a, **k):
        raise AssertionError("urlopen used")
    monkeypatch.setattr(updates.urllib.request, "urlopen", refuse)
    assert updates.fetch_latest()["version"] == "9.0.0"
    assert seen == [(updates.LATEST_URL, "application/vnd.github+json",
                     updates.MAX_LATEST_ANSWER, 10, updates.LATEST_DEADLINE)]


@pytest.fixture
def answers(monkeypatch):
    """Every HTTP answer opened while the test runs. They are kept here, so
    one counts as closed only if the code closed it, not the garbage
    collector."""
    made = []
    init = http.client.HTTPResponse.__init__

    def keep(self, *args, **kwargs):
        init(self, *args, **kwargs)
        made.append(self)
    monkeypatch.setattr(http.client.HTTPResponse, "__init__", keep)
    return made


def redirect_to(status, location):
    def answer(h):
        h.send_response(status)
        h.send_header("Location", location)
        h.send_header("Content-Length", "0")
        h.end_headers()
    return answer


def failure(url, **kwargs):
    with pytest.raises(fetch.Error) as e:
        get(url, **kwargs)
    return e.value


def test_a_good_answer_is_closed(server, answers):
    assert get(server.url) == BODY
    assert len(answers) == 1 and answers[0].closed


@pytest.mark.parametrize("status", [403, 404, 500, 503])
def test_an_http_error_is_closed(server, answers, status):
    server.answer = lambda h: h.send_body(b"error", status)
    e = failure(server.url)
    assert (e.kind, e.code, str(e)) == ("http", status, f"HTTP {status}")
    assert e.__cause__ is None and e.__suppress_context__
    assert len(answers) == 1 and answers[0].closed


@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
@pytest.mark.parametrize("location", ["https://example.org/evil.json",
                                      "/other.json"],
                         ids=["other origin", "same origin"])
def test_a_refused_redirect_is_closed(server, answers, status, location):
    server.answer = redirect_to(status, location)
    e = failure(server.url)
    assert e.kind == "redirect" and e.code is None
    assert str(e).startswith("redirected to ") and str(e).endswith(location)
    assert [p for p, _h in server.requests] == ["/file.json"]   # not followed
    assert len(answers) == 1 and answers[0].closed


def test_an_answer_refused_while_reading_is_closed(server, answers):
    server.answer = lambda h: h.send_body(b"x" * 2000)
    assert failure(server.url).kind == "too_big"
    assert len(answers) == 1 and answers[0].closed


@pytest.mark.parametrize("answer, expected", [
    (lambda h: h.send_body(b"error", 404), ("http", "HTTP 404")),
    (redirect_to(302, "/other.json"), ("redirect", "redirected to http://")),
])
def test_a_failing_close_doesnt_hide_the_error(server, monkeypatch, answers,
                                               answer, expected):
    """As in the warning from CI: closing the answer raises "I/O
    operation on closed file"; the error is still the one about the
    answer."""
    close = http.client.HTTPResponse.close

    def failing_close(self):
        close(self)
        raise ValueError("I/O operation on closed file")
    monkeypatch.setattr(http.client.HTTPResponse, "close", failing_close)
    server.answer = answer
    e = failure(server.url)
    assert e.kind == expected[0] and str(e).startswith(expected[1])
    assert answers[0].closed


@pytest.mark.parametrize("error", [OSError("gone"), ValueError("closed")])
def test_release_drops_only_what_closing_can_raise(error):
    class Answer:
        def close(self):
            raise error
    fetch.release(Answer())                 # nothing raised


def test_release_of_no_answer():
    fetch.release(None)


def test_release_doesnt_hide_other_errors():
    class Answer:
        def close(self):
            raise RuntimeError("a bug")
    with pytest.raises(RuntimeError):
        fetch.release(Answer())


def test_no_hardware_here():
    assert not {"device", "inputs", "leds", "display", "capabilities"} \
        & set(vars(fetch))


# -- read_body(), on its own ---------------------------------------------------

class Body:
    """An open answer: hands out pieces, records what read1 was asked;
    a piece that is an exception is raised."""

    def __init__(self, pieces, length=None):
        self.pieces = list(pieces)
        self.headers = {} if length is None else {"Content-Length": length}
        self.asked = []

    def read1(self, size):
        self.asked.append(size)
        if not self.pieces:
            return b""
        piece = self.pieces.pop(0)
        if isinstance(piece, BaseException):
            raise piece
        assert len(piece) <= size, "more than read1 was asked for"
        return piece


class Clock:
    """A clock that moves on by step at each look."""

    def __init__(self, step=0.0):
        self.now, self.step = 0.0, step

    def __call__(self):
        self.now += self.step
        return self.now


def read(body, limit=10, deadline_at=100, clock=None):
    return fetch.read_body(body, limit, deadline_at, clock or Clock())


def read_error(body, **kwargs):
    with pytest.raises(fetch.Error) as e:
        read(body, **kwargs)
    return e.value


@pytest.mark.parametrize("length", [None, "9"], ids=["no-length", "length"])
def test_read_body_below_the_limit(length):
    assert read(Body([b"abc", b"def", b"ghi"], length)) == b"abcdefghi"


@pytest.mark.parametrize("length", [None, "10"], ids=["no-length", "length"])
def test_read_body_exactly_the_limit(length):
    body = Body([b"x" * 10], length)
    assert read(body) == b"x" * 10
    assert body.asked == [11, 1]       # one byte more is asked, none comes


@pytest.mark.parametrize("length", [None, "", "abc", "-5", "1e3", " 5"],
                         ids=["none", "empty", "text", "negative", "float", "space"])
def test_read_body_over_the_limit_without_a_usable_length(length):
    body = Body([b"x" * 6, b"x" * 5, b"x" * 1000], length)
    e = read_error(body)
    assert (e.kind, str(e)) == ("too_big", "more than 10 bytes")
    # 6 + 5 = 11 bytes read: never more than one past the limit is asked
    assert body.asked == [11, 5]


def test_read_body_refuses_an_announced_size_before_reading():
    body = Body([b"x" * 5], "11")
    e = read_error(body)
    assert (e.kind, str(e)) == ("too_big", "11 bytes announced")
    assert body.asked == []


def test_read_body_cut_short():
    e = read_error(Body([b"abc"], "8"))
    assert (e.kind, str(e)) == ("offline", "3 of 8 bytes came")


def test_read_body_of_nothing():
    assert read(Body([], "0")) == b""
    assert read(Body([])) == b""


@pytest.mark.parametrize("error", [
    http.client.IncompleteRead(b"ab", 5), ConnectionResetError("reset"),
    TimeoutError("timed out"),
])
def test_read_body_passes_errors_of_the_connection_on(error):
    with pytest.raises(type(error)):
        read(Body([b"ab", error]))


def test_read_body_stops_at_the_deadline():
    # each look at the clock is 1 s later; reading may go until 3.5 s:
    # 1 read 2, 3 read 4 -> past it, stopped with 8 pieces still to come
    body = Body([b"a"] * 10)
    e = read_error(body, deadline_at=3.5, clock=Clock(step=1))
    assert (e.kind, str(e)) == ("timeout", "the download took too long")
    assert len(body.asked) == 2 and len(body.pieces) == 8


def test_read_body_past_the_deadline_reads_nothing():
    body = Body([b"a"])
    assert read_error(body, deadline_at=0.5, clock=Clock(step=1)).kind == "timeout"
    assert body.asked == []


def test_read_body_just_before_the_deadline():
    # looks at 1, read "ab", 2; at 3 the end is read, 4 after it: 4 is not
    # past 4 (the read that finds the end is checked too, see below)
    clock = Clock(step=1)
    assert read(Body([b"ab"]), deadline_at=4, clock=clock) == b"ab"
    assert clock.now == 4


def test_read_body_past_the_deadline_at_the_end():
    """The read that finds the end is checked too: an answer that only
    ended after the deadline is no answer in time."""
    e = read_error(Body([b"ab"]), deadline_at=3, clock=Clock(step=1))
    assert (e.kind, str(e)) == ("timeout", "the download took too long")


def test_iter_body_hands_out_the_pieces_as_they_come():
    body = Body([b"abc", b"de"], "5")
    pieces = fetch.iter_body(body, 5, 100, Clock())
    assert next(pieces) == b"abc" and body.asked == [6]     # nothing read ahead
    assert list(pieces) == [b"de"] and body.asked == [6, 3, 1]


def test_iter_body_reached_counts_only_when_asked():
    """The AppImage download asks for reached (>=); every other caller,
    read_body() among them, keeps "past" (>)."""
    assert read(Body([b"ab"]), deadline_at=4, clock=Clock(step=1)) == b"ab"
    body = Body([b"ab"])
    with pytest.raises(fetch.Error) as e:
        list(fetch.iter_body(body, 10, 1, Clock(step=1), reached=True))
    assert e.value.kind == "timeout" and body.asked == []    # none started at it


def test_iter_body_checks_like_read_body():
    with pytest.raises(fetch.Error) as e:
        list(fetch.iter_body(Body([b"x"], "6"), 5, 100, Clock()))
    assert (e.value.kind, str(e.value)) == ("too_big", "6 bytes announced")
    with pytest.raises(fetch.Error) as e:
        list(fetch.iter_body(Body([b"x" * 6]), 5, 100, Clock()))
    assert e.value.kind == "too_big"
    with pytest.raises(fetch.Error) as e:
        list(fetch.iter_body(Body([b"abc"], "5"), 5, 100, Clock()))
    assert (e.value.kind, str(e.value)) == ("offline", "3 of 5 bytes came")


def test_read_body_of_a_real_chunked_answer(server):
    def chunked(h):
        h.send_response(200)
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        h.wfile.write(b"3\r\nabc\r\n4\r\ndefg\r\n0\r\n\r\n")
    server.answer = chunked
    import urllib.request
    with urllib.request.urlopen(server.url, timeout=5) as response:
        assert fetch.read_body(response, 7, time.monotonic() + 5) == b"abcdefg"


def test_read_body_of_a_real_chunked_answer_cut_short(server):
    def chunked(h):
        h.send_response(200)
        h.send_header("Transfer-Encoding", "chunked")
        h.end_headers()
        h.wfile.write(b"10\r\nabc")
    server.answer = chunked
    import urllib.request
    with urllib.request.urlopen(server.url, timeout=5) as response, \
            pytest.raises(http.client.IncompleteRead):
        fetch.read_body(response, 100, time.monotonic() + 5)


# -- open_https(): redirects to https:// only (pictures) ----------------------

class LoopbackHttps(urllib.request.HTTPHandler):
    """Serves https:// addresses from local plain-HTTP servers, for tests.
    Only the way to the server changes (no TLS here; that stays urllib's,
    see test_open_https_checks_certificates); redirects, HTTP errors and
    everything else run through urllib as with real servers."""
    handler_order = 400                     # before urllib's HTTPSHandler

    def __init__(self, hosts):
        super().__init__()
        self.hosts = hosts                  # host name -> local port

    def https_open(self, req):
        def connect(host, timeout=None, **kwargs):
            # host names are the same in any case, as for DNS; one without
            # a server gets a port nobody listens on: refused on connecting
            port = self.hosts.get(host.lower()) or self.closed_port()
            return http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
        return self.do_open(connect, req)

    @staticmethod
    def closed_port():
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            return s.getsockname()[1]


@pytest.fixture
def https_servers(monkeypatch):
    """serve(name): a local Server for https://name/ in open_https()."""
    hosts, made = {}, []
    real = urllib.request.build_opener
    monkeypatch.setattr(fetch.urllib.request, "build_opener",
                        lambda *handlers: real(*handlers, LoopbackHttps(hosts)))

    def serve(name):
        s = Server()
        hosts[name] = s.httpd.server_port
        made.append(s)
        return s
    yield serve
    for s in made:
        s.close()


@pytest.fixture
def lookups(monkeypatch):
    """Every host name looked up while the test runs."""
    asked = []
    real_getaddrinfo, real_gethostbyname = socket.getaddrinfo, socket.gethostbyname

    def getaddrinfo(host, *a, **k):
        asked.append(host)
        return real_getaddrinfo(host, *a, **k)

    def gethostbyname(host):
        asked.append(host)
        return real_gethostbyname(host)
    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket, "gethostbyname", gethostbyname)
    return asked


def open_https_body(url):
    with fetch.open_https(urllib.request.Request(url), 5) as response:
        return response.geturl(), response.read()


@pytest.mark.parametrize("location, final", [
    ("https://other.example/b.json", "https://other.example/b.json"),
    ("/b.json", "https://start.example/b.json"),                    # relative
    ("//other.example/b.json", "https://other.example/b.json"),     # same scheme
    ("HTTPS://Other.Example/b.json", "https://Other.Example/b.json"),  # upper case
])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_open_https_follows_https_redirects(https_servers, answers, location, final, status):
    start, other = https_servers("start.example"), https_servers("other.example")

    def answer(h):
        if h.path == "/a.json":
            redirect_to(status, location)(h)
        else:
            h.send_body(BODY)
    start.answer = other.answer = answer
    assert open_https_body("https://start.example/a.json") == (final, BODY)
    asked = start.requests + other.requests
    assert [p for p, _h in asked] == ["/a.json", "/b.json"]
    assert all("Authorization" not in h for _p, h in asked)
    assert answers and all(a.closed for a in answers)


@pytest.mark.parametrize("location", [
    "http://never-looked-up.invalid/b.json", "HTTP://never-looked-up.invalid/b.json",
    "ftp://never-looked-up.invalid/b.json",
])
def test_open_https_refuses_other_redirects_before_any_lookup(
        https_servers, answers, lookups, location):
    start = https_servers("start.example")
    start.answer = redirect_to(302, location)
    with pytest.raises(fetch.Error) as e:
        open_https_body("https://start.example/a.json")
    assert (e.value.kind, str(e.value)) == ("redirect", "a redirect away from HTTPS (HTTP 302)")
    assert "never-looked-up" not in str(e.value) + repr(e.value)
    assert "never-looked-up.invalid" not in lookups
    assert len(start.requests) == 1
    assert answers and all(a.closed for a in answers)


def test_open_https_refuses_a_relative_redirect_from_http(server, answers):
    """The rule is about where a redirect leads: from an http:// start, a
    relative one leads to http:// as well."""
    server.answer = redirect_to(302, "/other.json")
    with pytest.raises(fetch.Error, match="away from HTTPS"):
        open_https_body(server.url)
    assert [p for p, _h in server.requests] == ["/file.json"]
    assert answers and all(a.closed for a in answers)


def test_open_https_stops_a_chain_at_its_insecure_step(https_servers, server, answers):
    start, other = https_servers("start.example"), https_servers("other.example")
    start.answer = redirect_to(302, "https://other.example/b.json")
    other.answer = redirect_to(302, server.url)                 # to http://
    with pytest.raises(fetch.Error, match="away from HTTPS"):
        open_https_body("https://start.example/a.json")
    assert len(start.requests) == len(other.requests) == 1
    assert server.requests == []
    assert answers and all(a.closed for a in answers)


@pytest.mark.parametrize("path", ["/loop", "/chain/0"], ids=["loop", "too-many"])
def test_open_https_keeps_urllibs_redirect_limits(https_servers, answers, path):
    start = https_servers("start.example")

    def answer(h):
        if h.path == "/loop":
            redirect_to(302, "/loop")(h)
        else:
            redirect_to(302, f"/chain/{int(h.path.rsplit('/', 1)[1]) + 1}")(h)
    start.answer = answer
    with pytest.raises(urllib.error.HTTPError) as e:
        open_https_body(f"https://start.example{path}")
    e.value.close()
    assert "infinite loop" in str(e.value)
    assert len(start.requests) <= 11
    assert answers and all(a.closed for a in answers)


def test_open_https_after_a_redirect_http_and_connection_errors_stay(https_servers, answers):
    start, other = https_servers("start.example"), https_servers("other.example")
    start.answer = lambda h: redirect_to(302, {
        "/404": "https://other.example/gone", "/away": "https://nowhere.example/x"}[h.path])(h)
    other.answer = lambda h: h.send_body(b"gone", 404)
    with pytest.raises(urllib.error.HTTPError) as e:
        open_https_body("https://start.example/404")
    e.value.close()
    assert e.value.code == 404
    with pytest.raises(urllib.error.URLError) as e:
        open_https_body("https://start.example/away")
    assert isinstance(e.value.reason, ConnectionRefusedError)
    assert answers and all(a.closed for a in answers)


class ClosingBody(io.BytesIO):
    def __init__(self, fail=None):
        super().__init__(b"")
        self.fail = fail

    def close(self):
        super().close()
        if self.fail:
            raise self.fail


@pytest.mark.parametrize("fail", [None, OSError("gone"),
                                  ValueError("I/O operation on closed file")])
def test_a_refused_redirect_is_closed_even_if_closing_fails(fail):
    req = urllib.request.Request("https://start.example/a.json")
    body = ClosingBody(fail)
    with pytest.raises(fetch.Error, match="away from HTTPS"):
        fetch._HttpsRedirect().redirect_request(
            req, body, 302, "Found", {}, "http://other.example/b.json")
    assert body.closed


def test_open_https_checks_certificates():
    """open_https() uses urllib's HTTPS as it is: certificates and host
    names checked, as for fetch.get()."""
    import ssl
    opener = urllib.request.build_opener(fetch._HttpsRedirect)
    assert any(isinstance(h, fetch._HttpsRedirect) for h in opener.handlers)
    https = [h for h in opener.handlers if isinstance(h, urllib.request.HTTPSHandler)]
    assert https
    context = https[0]._context      # None, or Python's default context
    if context is not None:
        assert context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname


def test_open_https_fails_on_a_server_without_tls(server):
    with pytest.raises(urllib.error.URLError):
        open_https_body(f"https://{server.address}/file.json")
