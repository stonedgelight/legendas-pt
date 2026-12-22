# -*- coding: utf-8 -*-
"""
LegendasPT - procura, descarrega e sincroniza legendas em portugues (PT-PT primeiro, PT-BR como recurso)
para os videos de uma ou mais pastas.

Sincronismo: usa como referencia, por esta ordem,
  1) legenda (normalmente inglesa) ao lado do video ou na subpasta Subs/
  2) legenda de texto embutida no proprio video (mkv/mp4)
  3) o audio do video (detecao de fala)

Fontes gratuitas: OpenSubtitles.org (API antiga, sem conta), Gestdown/Addic7ed (sem conta),
e, se puseres chaves gratuitas nas Definicoes, OpenSubtitles.com e SubDL.

Uso:
  janela:    LegendasPT.bat   (ou: python legendas_pt.py)
  sem janela: python legendas_pt.py --auto "C:\\pasta1" "C:\\pasta2" [--substituir]
              [--modo ptpt_primeiro|melhor|so_ptpt|so_ptbr] [--exigencia rigorosa|normal|tolerante] [--max 15]
"""
import os, re, sys, io, json, gzip, zipfile, time, struct, shutil, threading, queue, subprocess, argparse, traceback
import urllib.request, urllib.parse, urllib.error
from difflib import SequenceMatcher

VERSION = "1.1"
APP_DIR = os.path.dirname(os.path.abspath(__file__))
CFG_PATH = os.path.join(APP_DIR, "definicoes.json")
LOG_PATH = os.path.join(APP_DIR, "ultimo_registo.txt")
UA = "LegendasPT v%s" % VERSION
VIDEO_EXT = {".mkv", ".mp4", ".avi", ".m4v", ".mov", ".wmv", ".ts", ".mpg", ".mpeg", ".webm"}
NO_WINDOW = 0x08000000 if os.name == "nt" else 0

try:
    import numpy as np
except ImportError:  # instala sozinho na primeira utilizacao
    subprocess.call([sys.executable, "-m", "pip", "install", "--user", "numpy"], creationflags=NO_WINDOW)
    import numpy as np

DEFAULT_CFG = {
    "modo_idioma": "ptpt_primeiro",   # ptpt_primeiro | melhor | so_ptpt | so_ptbr
    "exigencia": "normal",            # rigorosa | normal | tolerante
    "max_candidatas": 15,             # por idioma e por video (cada uma = 1 download, depois fica em cache)
    "guardar_alternativas": True,
    "repescar_ptpt": True,            # videos que so tem PT-BR: voltar a procurar PT-PT
    "substituir": False,
    "subpastas": True,
    "sincronizar": True,
    "usar_audio": True,
    "opensubtitles_com_api_key": "",
    "opensubtitles_com_user": "",
    "opensubtitles_com_pass": "",
    "subdl_api_key": "",
    "ultimas_pastas": [],
}


MODOS = [("ptpt_primeiro", "PT-PT primeiro; PT-BR só se nenhuma PT-PT sincronizar bem"),
         ("melhor", "Comparar PT-PT e PT-BR e ficar com o melhor sincronismo"),
         ("so_ptpt", "Só PT-PT"),
         ("so_ptbr", "Só PT-BR")]
EXIGENCIAS = [("rigorosa", "Rigorosa"), ("normal", "Normal"), ("tolerante", "Tolerante")]


def load_cfg():
    cfg = dict(DEFAULT_CFG)
    old = {}
    try:
        with open(CFG_PATH, encoding="utf-8") as f:
            old = json.load(f)
    except Exception:
        pass
    cfg.update(old)
    if "modo_idioma" not in old and old.get("aceitar_ptbr") is False:   # definicoes da versao 1.0
        cfg["modo_idioma"] = "so_ptpt"
    for k in ("aceitar_ptbr", "candidatos_por_episodio"):
        cfg.pop(k, None)
    return cfg


def save_cfg(cfg):
    try:
        with open(CFG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


# ----------------------------------------------------------------------------- registo
class Log:
    def __init__(self, sink=None):
        self.sink = sink
        self.f = open(LOG_PATH, "w", encoding="utf-8")

    def __call__(self, msg, level="info"):
        line = time.strftime("%H:%M:%S ") + msg
        self.f.write(line + "\n"); self.f.flush()
        if self.sink:
            self.sink(msg, level)
        else:
            try:
                print(msg)
            except Exception:
                print(msg.encode("ascii", "replace").decode())

    def debug(self, msg):
        self.f.write(time.strftime("%H:%M:%S ") + "   . " + msg + "\n"); self.f.flush()


# ----------------------------------------------------------------------------- HTTP
def http(url, headers=None, data=None, timeout=30, method=None):
    h = {"User-Agent": UA, "Accept-Encoding": "identity"}
    if headers:
        h.update(headers)
    if isinstance(data, (dict, list)):
        data = json.dumps(data).encode()
        h.setdefault("Content-Type", "application/json")
    req = urllib.request.Request(url, headers=h, data=data, method=method)
    last = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.status, r.read(), dict(r.headers)
        except urllib.error.HTTPError as e:
            body = b""
            try:
                body = e.read()
            except Exception:
                pass
            if e.code in (429, 502, 503, 504) and attempt < 2:
                time.sleep(3 + attempt * 4)
                continue
            return e.code, body, dict(e.headers or {})
        except Exception as e:
            last = e
            time.sleep(2)
    raise last


def http_json(url, headers=None, **kw):
    st, body, _ = http(url, headers=headers, **kw)
    if st != 200:
        raise RuntimeError("HTTP %s %s" % (st, body[:150]))
    return json.loads(body.decode("utf-8", "replace"))


# ----------------------------------------------------------------------------- SRT
TS = re.compile(r"(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})\s*-->\s*(\d+):(\d{1,2}):(\d{1,2})[,.](\d{1,3})")


def decode_bytes(b):
    if b.startswith(b"\xef\xbb\xbf"):
        return b[3:].decode("utf-8", "replace")
    if b.startswith(b"\xff\xfe") or b.startswith(b"\xfe\xff"):
        return b.decode("utf-16", "replace")
    try:
        return b.decode("utf-8")
    except UnicodeDecodeError:
        pass
    try:
        import chardet
        enc = chardet.detect(b[:200000]).get("encoding") or "cp1252"
        if enc.lower() in ("ascii",):
            enc = "cp1252"
        return b.decode(enc, "replace")
    except Exception:
        return b.decode("cp1252", "replace")


def parse_srt(text):
    text = text.replace("\r\r\n", "\n").replace("\r\n", "\n").replace("\r", "\n")
    cues = []
    blocks = re.split(r"\n\s*\n", text.strip())
    for blk in blocks:
        lines = blk.split("\n")
        for i, ln in enumerate(lines[:3]):
            m = TS.search(ln)
            if m:
                g = [int(x) for x in m.groups()]
                ms1 = int(m.group(4).ljust(3, "0")); ms2 = int(m.group(8).ljust(3, "0"))
                s = g[0] * 3600 + g[1] * 60 + g[2] + ms1 / 1000.0
                e = g[4] * 3600 + g[5] * 60 + g[6] + ms2 / 1000.0
                body = "\n".join(lines[i + 1:]).strip()
                if body and e > s:
                    cues.append([s, e, body])
                break
    cues.sort(key=lambda c: c[0])
    return cues


def parse_ass(text):
    cues = []
    fmt = None
    for ln in text.splitlines():
        if ln.startswith("Format:") and fmt is None and "Start" in ln:
            fmt = [x.strip().lower() for x in ln[7:].split(",")]
        if ln.startswith("Dialogue:") and fmt:
            parts = ln[9:].split(",", len(fmt) - 1)
            d = dict(zip(fmt, parts))
            def t(x):
                h, m, s = x.strip().split(":")
                return int(h) * 3600 + int(m) * 60 + float(s)
            try:
                txt = re.sub(r"\{[^}]*\}", "", d.get("text", "")).replace("\\N", "\n").strip()
                if txt:
                    cues.append([t(d["start"]), t(d["end"]), txt])
            except Exception:
                pass
    cues.sort(key=lambda c: c[0])
    return cues


def parse_any(text):
    if "[Events]" in text and "Dialogue:" in text:
        return parse_ass(text)
    return parse_srt(text)


def fmt_ts(t):
    t = max(0.0, t)
    ms = int(round(t * 1000))
    h, ms = divmod(ms, 3600000); m, ms = divmod(ms, 60000); s, ms = divmod(ms, 1000)
    return "%02d:%02d:%02d,%03d" % (h, m, s, ms)


def write_srt(cues, path):
    out = []
    for i, (s, e, txt) in enumerate(cues, 1):
        out.append("%d\n%s --> %s\n%s\n" % (i, fmt_ts(s), fmt_ts(e), txt.strip()))
    with open(path, "w", encoding="utf-8-sig", newline="\r\n") as f:
        f.write("\n".join(out))


def is_noise_cue(txt):
    t = re.sub(r"<[^>]+>", "", txt).strip()
    t2 = re.sub(r"[\[\(][^\]\)]*[\]\)]", "", t)
    t2 = re.sub(r"[♪♫#\-\s]", "", t2)
    return len(t2) == 0


AD_RE = re.compile(r"(opensubtitles|subtitles by|synced by|ripped by|legenda(s|do|da)?\s*(:|por\b|de\b|feitas|feita|traduzida)|"
                   r"sincronia|sincroniza[cçd]|ressincroniza|avalie esta legenda|%url%|tradu[cç][aã]o\s*:|tradu[zç]|revis[aã]o\s*:|"
                   r"www\.|https?://|\.com\b|\.org\b|\.net\b|\.pt\b|addic7ed|subscene|legendas\.tv|insubs|pt-subs|"
                   r"support us|become vip|advertise your|equipe\b|equipa\b.*legenda|legendagem|^\s*@\w|\s@[\w.]{3,}\s*$)", re.I)


def clean_ads(cues):
    """Remove creditos de legendadores e publicidade (normalmente no inicio ou no fim)."""
    res = []
    n = len(cues)
    for i, c in enumerate(cues):
        txt = re.sub(r"<[^>]+>", "", c[2])
        near_edge = i < 4 or i >= n - 6
        if AD_RE.search(txt) and (len(txt) < 160) and (near_edge or re.search(r"%url%|www\.|https?://|opensubtitles", txt, re.I)):
            continue
        res.append(c)
    return res


# ----------------------------------------------------------------------------- idioma
PT_MARK = [r"\bestás\b", r"\btens\b", r"\bpodes\b", r"\bqueres\b", r"\bsabes\b", r"\bfazes\b", r"\bvais\b", r"\bés\b",
           r"\bestou a \w+r\b", r"\bestá a \w+r\b", r"\bestão a \w+r\b", r"\bestava a \w+r\b", r"\bandas a\b",
           r"\braparig", r"\bmiúd", r"\bfixe\b", r"\bgajo", r"\bcasa de banho\b", r"\btelemóvel", r"\bautocarro",
           r"\bcomboio", r"\bequipa\b", r"\bfacto\b", r"\bcontacto", r"\becrã", r"\bpequeno-almoço", r"\bpá\b",
           r"\bconsigo\b", r"\btu\b", r"\bvós\b", r"\bóptim", r"\bacção\b", r"\bdirecç", r"\bcheira-me\b", r"\bpercebes\b",
           r"\bbué\b", r"\bpronto\b", r"\btipo\b", r"-te\b", r"-lo\b", r"-la\b", r"\bdeixa-me\b", r"\bdiz-me\b"]
BR_MARK = [r"\bvocê", r"\bcê\b", r"\bestou \w+ndo\b", r"\bestá \w+ndo\b", r"\bestão \w+ndo\b", r"\bestava \w+ndo\b",
           r"\bestamos \w+ndo\b", r"\bgaroto", r"\bgarota", r"\bmoleque", r"\bbanheiro", r"\bcelular", r"\bônibus",
           r"\btrem\b", r"\btime\b", r"\bfato\b", r"\bcontato", r"\btela\b", r"\bcafé da manhã", r"\bcara\b", r"\blegal\b",
           r"\bótim", r"\bação\b", r"\bdireç", r"\btá\b", r"\bpra\b", r"\bpro\b", r"\bné\b", r"\bme diga\b", r"\bme deixa\b",
           r"\bentende\?", r"\bnossa\b", r"\bgalera\b", r"\bbeleza\b", r"\bvaleu\b", r"\ba gente\b"]
EN_MARK = [r"\bthe\b", r"\byou\b", r"\band\b", r"\bwhat\b", r"\bis\b"]
PT_RE = [re.compile(x, re.I) for x in PT_MARK]
BR_RE = [re.compile(x, re.I) for x in BR_MARK]
EN_RE = [re.compile(x, re.I) for x in EN_MARK]


def detect_lang(cues):
    txt = " ".join(c[2] for c in cues)
    txt = re.sub(r"<[^>]+>", " ", txt)
    pt = sum(len(r.findall(txt)) for r in PT_RE)
    br = sum(len(r.findall(txt)) for r in BR_RE)
    en = sum(len(r.findall(txt)) for r in EN_RE)
    words = max(1, len(txt.split()))
    if en > 0.04 * words and en > (pt + br):
        return "en", pt, br
    if pt == 0 and br == 0:
        return "?", pt, br
    if pt >= 1.4 * br:
        return "pt-PT", pt, br
    if br >= 1.4 * pt:
        return "pt-BR", pt, br
    return "pt-?", pt, br


# ----------------------------------------------------------------------------- videos
SE_RE = [re.compile(r"[Ss](\d{1,2})[ ._-]?[Ee](\d{1,3})"), re.compile(r"\b(\d{1,2})[xX](\d{2,3})\b"),
         re.compile(r"[Ss]eason[ ._-]?(\d{1,2})[ ._-]*[Ee]pisode[ ._-]?(\d{1,3})", re.I)]
JUNK = re.compile(r"\b(720p|1080p|2160p|480p|4k|bluray|blu-ray|brrip|bdrip|webrip|web-dl|web|hdtv|x264|x265|h264|h265|hevc|aac|dts|"
                  r"ac3|ddp?5\.1|10bit|proper|repack|extended|uncut|remastered|complete|season|dvdrip|xvid)\b.*$", re.I)


class Video:
    def __init__(self, path):
        self.path = path
        self.dir = os.path.dirname(path)
        self.name = os.path.basename(path)
        self.base, self.ext = os.path.splitext(self.name)
        self.season = self.episode = None
        self.title = ""
        self.year = None
        self.parse()

    def parse(self):
        s = self.base
        for r in SE_RE:
            m = r.search(s)
            if m:
                self.season, self.episode = int(m.group(1)), int(m.group(2))
                self.title = s[:m.start()]
                break
        if self.season is None:
            m = re.search(r"\b(19\d\d|20\d\d)\b", s)
            if m:
                self.year = int(m.group(1)); self.title = s[:m.start()]
            else:
                self.title = JUNK.sub("", s)
        t = re.sub(r"[._]+", " ", self.title)
        t = re.sub(r"[\[\(].*?[\]\)]", " ", t)
        t = re.sub(r"\s+-\s*$", "", t)
        self.title = re.sub(r"\s+", " ", t).strip(" -")
        if self.title and self.title == self.title.lower():
            self.title = " ".join(w.capitalize() if len(w) > 3 or i == 0 else w for i, w in enumerate(self.title.split()))
        if not self.title:  # nome so com SxxExx: usa a pasta
            pt = os.path.basename(self.dir)
            pt = re.split(r"[Ss]\d{1,2}|[Ss]eason", pt)[0]
            self.title = re.sub(r"[._]+", " ", pt).strip(" -")

    @property
    def is_episode(self):
        return self.season is not None

    def tag(self):
        if self.is_episode:
            return "%s S%02dE%02d" % (self.title, self.season, self.episode)
        return self.title + (" (%d)" % self.year if self.year else "")

    def release_tokens(self):
        return set(t for t in re.split(r"[ ._\-\[\]\(\)]+", self.base.lower()) if t)


def find_videos(folder, recursive=True):
    res = []
    for root, dirs, files in os.walk(folder):
        dirs[:] = [d for d in dirs if not d.startswith(("_LegendasPT", "."))]
        for f in sorted(files):
            if os.path.splitext(f)[1].lower() in VIDEO_EXT and "sample" not in f.lower():
                p = os.path.join(root, f)
                try:
                    if os.path.getsize(p) > 30 * 1024 * 1024:
                        res.append(Video(p))
                except OSError:
                    pass
        if not recursive:
            break
    return res


def oshash(path):
    bs = 65536
    size = os.path.getsize(path)
    h = size
    with open(path, "rb") as f:
        for _ in range(bs // 8):
            h = (h + struct.unpack("<q", f.read(8))[0]) & 0xFFFFFFFFFFFFFFFF
        f.seek(max(0, size - bs))
        for _ in range(bs // 8):
            h = (h + struct.unpack("<q", f.read(8))[0]) & 0xFFFFFFFFFFFFFFFF
    return "%016x" % h, size


def ffbin(name):
    p = shutil.which(name)
    if p:
        return p
    for c in (os.path.join(APP_DIR, "bin", name + ".exe"), os.path.join(APP_DIR, "bin", name)):
        if os.path.exists(c):
            return c
    return None


def video_duration(v):
    fp = ffbin("ffprobe")
    if not fp:
        return None
    try:
        out = subprocess.run([fp, "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", v.path],
                             capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW).stdout.strip()
        return float(out)
    except Exception:
        return None


# ----------------------------------------------------------------------------- referencia de sincronismo
def _norm(s):
    return re.sub(r"[^a-z0-9]", "", s.lower())


SUB_EXT = (".srt", ".ass", ".ssa")
RE_BR = re.compile(r"(brazil|brasil|pt[-_ ]?br|\bpob\b|\bbr\b)", re.I)
RE_PT = re.compile(r"(portugu|\bpor\b|\bpt\b|pt[-_ ]?pt)", re.I)
RE_EN = re.compile(r"(english|\beng\b|\ben\b)", re.I)


def local_sub_files(v):
    """Legendas ja existentes junto do video: ao lado (mesmo nome) e nas subpastas Subs/Subtitles/Legendas."""
    files = []
    nb = _norm(v.base)
    ours = {os.path.basename(v.base + ".pt-PT.srt").lower(), os.path.basename(v.base + ".pt-BR.srt").lower()}
    for f in os.listdir(v.dir):
        if f.lower().endswith(SUB_EXT) and _norm(f).startswith(nb) and f.lower() not in ours:
            files.append(os.path.join(v.dir, f))
    n_videos = len([x for x in os.listdir(v.dir) if os.path.splitext(x)[1].lower() in VIDEO_EXT])
    for sd in ("Subs", "subs", "Sub", "Subtitles", "subtitles", "Legendas", "legendas"):
        d = os.path.join(v.dir, sd)
        if not os.path.isdir(d):
            continue
        for root, _, fs in os.walk(d):
            for f in fs:
                if not f.lower().endswith(SUB_EXT):
                    continue
                p = os.path.join(root, f)
                rel = _norm(os.path.relpath(p, d))
                if nb in rel or n_videos == 1 or (v.is_episode and re.search(r"s0?%de0?%d(?!\d)" % (v.season, v.episode), rel)):
                    if p not in files:
                        files.append(p)
    return files


def sub_lang_from_name(p, v):
    n = os.path.relpath(p, v.dir)
    n = n[len(v.base):] if os.path.basename(p).startswith(v.base) else n
    n = re.sub(r"[._]", " ", os.path.splitext(n)[0])
    if RE_BR.search(n):
        return "pt-BR"
    if RE_PT.search(n):
        return "pt-PT"
    if RE_EN.search(n):
        return "en"
    return "?"


def local_pt_candidates(v):
    """Legendas portuguesas que ja vieram com o video (ex.: Subs\\Portuguese.srt): testadas primeiro, sem downloads."""
    res = []
    for p in local_sub_files(v):
        lang = sub_lang_from_name(p, v)
        if lang not in ("pt-PT", "pt-BR") or "forced" in p.lower():
            continue
        def fetch(p=p):
            with open(p, "rb") as f:
                return decode_bytes(f.read())
        res.append(Cand("Pasta do vídeo", lang, os.path.relpath(p, v.dir), fetch, 100.0))
    return res


def find_reference(v, log, cfg, duration=None):
    """Devolve (cues, descricao) ou ("AUDIO"/None, motivo). Ignora legendas portuguesas e forcadas,
    prefere inglês e rejeita legendas que nao cobrem o video (ex.: Forced.jpn.srt com 27 linhas)."""
    cands = []
    for p in local_sub_files(v):
        lang = sub_lang_from_name(p, v)
        low = os.path.basename(p).lower()
        if lang in ("pt-PT", "pt-BR") or "legendaspt" in low or "forced" in low or "foreign" in low:
            continue
        try:
            with open(p, "rb") as f:
                cues = [c for c in parse_any(decode_bytes(f.read())) if not is_noise_cue(c[2])]
        except Exception as e:
            log.debug("ref falhou %s: %s" % (p, e)); continue
        if duration:
            span = (cues[-1][1] - cues[0][0]) if cues else 0
            minimo = max(40, 2.0 * duration / 60)
            if len(cues) < minimo or span < 0.5 * duration:
                log.debug("referencia rejeitada (nao cobre o video): %s (%d linhas)" % (p, len(cues)))
                continue
        elif len(cues) < 40:
            continue
        score = (10 if lang == "en" else 0) + (2 if os.path.basename(p).startswith(v.base) else 0)
        score -= 1 if re.search(r"(sdh|\bhi\b|cc)", low) else 0
        score += min(len(cues), 2000) / 1000.0
        cands.append((score, p, cues))
    if cands:
        cands.sort(key=lambda x: x[0], reverse=True)
        sc, p, cues = cands[0]
        return cues, "legenda " + os.path.relpath(p, v.dir)
    # legenda embutida
    fp, fm = ffbin("ffprobe"), ffbin("ffmpeg")
    if fp and fm:
        try:
            out = subprocess.run([fp, "-v", "error", "-select_streams", "s", "-show_entries",
                                  "stream=index,codec_name:stream_tags=language,title", "-of", "json", v.path],
                                 capture_output=True, text=True, timeout=60, creationflags=NO_WINDOW).stdout
            streams = json.loads(out or "{}").get("streams", [])
            text_codecs = {"subrip", "ass", "ssa", "mov_text", "webvtt", "text"}
            streams = [s for s in streams if s.get("codec_name") in text_codecs]
            def pri(s):
                lang = (s.get("tags", {}).get("language") or "").lower()
                title = (s.get("tags", {}).get("title") or "").lower()
                return (lang in ("eng", "en"), "forced" not in title)
            streams.sort(key=pri, reverse=True)
            for s in streams:
                r = subprocess.run([fm, "-v", "error", "-i", v.path, "-map", "0:%d" % s["index"], "-f", "srt", "-"],
                                   capture_output=True, timeout=300, creationflags=NO_WINDOW)
                cues = parse_srt(decode_bytes(r.stdout))
                if len(cues) > 20:
                    return cues, "legenda embutida (faixa %d, %s)" % (s["index"], s.get("tags", {}).get("language", "?"))
        except Exception as e:
            log.debug("embutida falhou: %s" % e)
    if cfg.get("usar_audio", True) and fm:
        return "AUDIO", "audio do video"
    return None, "sem referencia (nem Subs, nem embutida, nem ffmpeg)"


# ----------------------------------------------------------------------------- sinais e alinhamento
RATE = 100  # amostras por segundo (10 ms)


class Ref:
    """Referencia de sincronismo: instantes de inicio/fim de fala (de uma legenda ou do audio)."""
    def __init__(self, starts, ends, kind):
        self.starts = np.asarray(sorted(starts), dtype=np.float64)
        self.ends = np.asarray(sorted(ends), dtype=np.float64)
        self.kind = kind  # "legenda" ou "audio"
        n = int(max(self.ends.max() if len(self.ends) else 0, self.starts.max() if len(self.starts) else 0) * RATE) + 4 * RATE
        self.sig_s = _impulses(self.starts, n)
        self.sig_e = _impulses(self.ends, n)
        self.n = n


def _impulses(times, n, sigma=0.12):
    sig = np.zeros(n, dtype=np.float64)
    idx = (np.asarray(times) * RATE).astype(np.int64)
    idx = idx[(idx >= 0) & (idx < n)]
    np.add.at(sig, idx, 1.0)
    k = int(sigma * RATE * 3)
    x = np.arange(-k, k + 1) / (sigma * RATE)
    g = np.exp(-0.5 * x * x)
    return np.minimum(np.convolve(sig, g, mode="same"), 1.0)


def ref_from_cues(cues):
    cues = [c for c in cues if not is_noise_cue(c[2])]
    return Ref([c[0] for c in cues], [c[1] for c in cues], "legenda")


def audio_ref(v, log):
    fm = ffbin("ffmpeg")
    sr = 8000
    r = subprocess.run([fm, "-v", "error", "-i", v.path, "-vn", "-ac", "1", "-ar", str(sr), "-f", "s16le", "-"],
                       capture_output=True, timeout=1800, creationflags=NO_WINDOW)
    a = np.frombuffer(r.stdout, dtype=np.int16).astype(np.float32)
    if a.size < sr * 10:
        raise RuntimeError("audio vazio")
    hop = sr // RATE
    n = a.size // hop
    frames = a[: n * hop].reshape(n, hop)
    d = np.diff(frames, axis=1)                      # realca a banda da voz
    e = np.log10(np.mean(d * d, axis=1) + 1e-3)
    e = np.convolve(e, np.ones(9) / 9, mode="same")
    # limiar adaptativo local (janela de 4 s) para lidar com musica de fundo
    w = 4 * RATE
    loc = np.convolve(e, np.ones(w) / w, mode="same")
    sp = (e > loc + 0.15).astype(np.int8)
    # fecha buracos curtos (<0.25 s) e remove fala curtissima (<0.15 s)
    sp = _close_open(sp, 25, 15)
    ch = np.diff(np.concatenate([[0], sp, [0]]))
    starts = np.where(ch == 1)[0] / RATE
    ends = np.where(ch == -1)[0] / RATE
    log.debug("audio: %d segmentos de fala" % len(starts))
    return Ref(starts, ends, "audio")


def _close_open(sp, gap, minlen):
    ch = np.diff(np.concatenate([[0], sp, [0]]))
    st = np.where(ch == 1)[0]; en = np.where(ch == -1)[0]
    segs = []
    for a, b in zip(st, en):
        if segs and a - segs[-1][1] < gap:
            segs[-1][1] = b
        else:
            segs.append([a, b])
    out = np.zeros_like(sp)
    for a, b in segs:
        if b - a >= minlen:
            out[a:b] = 1
    return out


def _xcorr_best(ref, cand, max_lag):
    n = 1
    while n < len(ref) + len(cand):
        n *= 2
    R = np.fft.rfft(ref, n)
    C = np.fft.rfft(cand, n)
    xc = np.fft.irfft(R * np.conj(C), n)
    lags = np.concatenate([np.arange(0, max_lag + 1), np.arange(-max_lag, 0)])
    idx = np.where(lags >= 0, lags, n + lags)
    vals = xc[idx]
    i = int(np.argmax(vals))
    return int(lags[i]), float(vals[i])


def match_rate(ref, cues, tol=0.4):
    """fracao de legendas cujo inicio coincide (+-tol s) com um inicio de fala da referencia."""
    st = np.array([c[0] for c in cues if not is_noise_cue(c[2])])
    if len(st) == 0 or len(ref.starts) == 0:
        return 0.0
    i = np.searchsorted(ref.starts, st)
    i0 = np.clip(i - 1, 0, len(ref.starts) - 1); i1 = np.clip(i, 0, len(ref.starts) - 1)
    d = np.minimum(np.abs(ref.starts[i0] - st), np.abs(ref.starts[i1] - st))
    return float(np.mean(d <= tol))


FPS_RATIOS = [1.0, 25 / 23.976, 23.976 / 25, 25 / 24, 24 / 25, 24 / 23.976, 23.976 / 24]


def _best_offset(cues, ref, center, window):
    st = np.array([c[0] for c in cues if not is_noise_cue(c[2])])
    en = np.array([c[1] for c in cues if not is_noise_cue(c[2])])
    if len(st) < 5:
        return center, 0.0
    offs = np.arange(center - window, center + window + 0.001, 0.1)
    A = np.clip(((st[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, ref.n - 1)
    B = np.clip(((en[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, ref.n - 1)
    sc = ref.sig_s[A].sum(0) + 0.6 * ref.sig_e[B].sum(0)
    k = int(np.argmax(sc))
    o = float(offs[k])
    return o, match_rate(ref, [[x + o, y + o, t] for x, y, t in cues])


def _refine_split(base, ref, g_off, g_q, min_cues=None, thr=0.15):
    """Referencia de audio: divide em trocos com desvios diferentes so quando o ganho e claro (cortes/intervalos).
    Devolve (cues, qualidade, n_trocos); qualidade = pico/mediana do perfil de correlacao."""
    window = 60.0
    if min_cues is None:
        min_cues = max(80, len(base) // 5)
    offs = np.arange(g_off - window, g_off + window + 0.001, 0.1)
    st = np.array([c[0] for c in base]); en = np.array([c[1] for c in base])
    A = np.clip(((st[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, ref.n - 1)
    B = np.clip(((en[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, ref.n - 1)
    S = (ref.sig_s[A] + 0.6 * ref.sig_e[B]).astype(np.float64)
    del A, B
    S[np.array([is_noise_cue(c[2]) for c in base])] = 0.0
    P = np.vstack([np.zeros((1, S.shape[1])), np.cumsum(S, axis=0)])
    def idx(o):
        return int(np.argmin(np.abs(offs - o)))
    def rec(lo, hi, c, depth):
        if depth >= 2 or hi - lo < 2 * min_cues:
            return [(lo, hi, c)]
        ic = idx(c)
        best = None
        for k in range(lo + min_cues, hi - min_cues, 5):
            for part, (a, b) in (("A", (lo, k)), ("B", (k, hi))):
                prof = P[b] - P[a]
                med = np.median(prof) + 1e-9
                g = (prof.max() - prof[ic]) / med
                if best is None or g > best[0]:
                    best = (g, k)
        if best is None or best[0] < thr:
            return [(lo, hi, c)]
        k = best[1]
        pa = P[k] - P[lo]; pb = P[hi] - P[k]
        oa, ob = float(offs[int(np.argmax(pa))]), float(offs[int(np.argmax(pb))])
        if pa.max() / (np.median(pa) + 1e-9) < 1.2 or pb.max() / (np.median(pb) + 1e-9) < 1.2:
            return [(lo, hi, c)]
        return rec(lo, k, oa, depth + 1) + rec(k, hi, ob, depth + 1)
    segs = rec(0, len(base), g_off, 0)
    out = []
    for lo, hi, o in segs:
        out += [[s + o, e + o, t] for s, e, t in base[lo:hi]]
    tot = P[-1]
    quality = float(tot.max() / (np.median(tot) + 1e-9))
    return out, quality, len(segs)


def _refine_dp(base, ref, g_off, g_q):
    """Programacao dinamica: desvio constante por troco, com custo por mudanca (legenda de referencia)."""
    offs = np.round(np.arange(-75.0, 75.001, 0.05) + g_off, 3)
    L = ref.n
    starts = np.array([c[0] for c in base]); ends = np.array([c[1] for c in base])
    A = np.clip(((starts[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, L - 1)
    B = np.clip(((ends[:, None] + offs[None, :]) * RATE).astype(np.int32), 0, L - 1)
    gain = (ref.sig_s[A] + 0.6 * ref.sig_e[B]).astype(np.float32)
    del A, B
    noise = np.array([is_noise_cue(c[2]) for c in base])
    gain[noise] = 0.0
    gain -= (0.003 * np.abs(offs - g_off)).astype(np.float32)[None, :]
    penalty = 9.0
    n, m = gain.shape
    dp = gain[0].copy(); back = np.zeros((n, m), dtype=np.int32)
    ar = np.arange(m)
    for i in range(1, n):
        j = int(np.argmax(dp))
        jump = dp[j] - penalty
        cj = jump > dp
        back[i] = np.where(cj, j, ar)
        dp = np.where(cj, jump, dp) + gain[i]
    path = np.zeros(n, dtype=np.int32); path[-1] = int(np.argmax(dp))
    for i in range(n - 1, 0, -1):
        path[i - 1] = back[i, path[i]]
    out = [[s + offs[path[i]], e + offs[path[i]], t] for i, (s, e, t) in enumerate(base)]
    q = match_rate(ref, out)
    segs = 1 + int(np.sum(np.diff(path) != 0))
    if q < g_q:
        return [[s + g_off, e + g_off, t] for s, e, t in base], g_q, 1
    return out, q, segs


def _local_fix(out, ref, n=30, step=15):
    """Verificacao final por janelas de ~30 legendas (tolerancia larga): corrige trocos que ficaram desviados,
    so quando pelo menos 2 janelas seguidas concordam num desvio com ganho claro (ex.: fim do episodio)."""
    out = sorted(out, key=lambda c: c[0])
    idx = [i for i, c in enumerate(out) if not is_noise_cue(c[2])]
    if len(idx) < 2 * n:
        return out, 0
    wide = Ref.__new__(Ref)
    wide.starts, wide.ends, wide.kind, wide.n = ref.starts, ref.ends, ref.kind, ref.n
    wide.sig_s, wide.sig_e = _impulses(ref.starts, ref.n, 0.35), _impulses(ref.ends, ref.n, 0.35)
    wins = []
    for a in range(0, len(idx) - step, step):
        w = idx[a:a + n]
        part = [out[i] for i in w]
        q0 = match_rate(wide, part, 0.6)
        o, _ = _best_offset(part, wide, 0.0, 12)
        q1 = match_rate(wide, [[x + o, y + o, t] for x, y, t in part], 0.6)
        wins.append((w[0], w[-1], o if (abs(o) >= 0.5 and q1 - q0 >= 0.1) else None))
    groups, cur = [], []
    for w in wins:
        if w[2] is not None and (not cur or abs(w[2] - cur[-1][2]) < 2.5):
            cur.append(w)
        else:
            if len(cur) >= 2:
                groups.append(cur)
            cur = [w] if w[2] is not None else []
    if len(cur) >= 2:
        groups.append(cur)
    if not groups:
        return out, 0
    res = [list(c) for c in out]
    changed = 0
    for g in groups:
        o = float(np.median([w[2] for w in g]))
        lo, hi = g[0][0], g[-1][1]
        if g[-1] is wins[-1]:
            hi = len(out) - 1
        # estende o inicio para tras enquanto as legendas encaixam melhor com o novo desvio
        def dist(t):
            k = np.searchsorted(ref.starts, t)
            c = [ref.starts[j] for j in (k - 1, k) if 0 <= j < len(ref.starts)]
            return min(abs(x - t) for x in c) if c else 99
        miss = 0
        i = lo - 1
        while i >= 0 and miss < 3:
            if is_noise_cue(out[i][2]):
                i -= 1; continue
            if dist(out[i][0] + o) + 0.3 < dist(out[i][0]):
                lo = i; miss = 0
            else:
                miss += 1
            i -= 1
        for i in range(lo, hi + 1):
            res[i][0] += o; res[i][1] += o; changed += 1
    if match_rate(wide, res, 0.6) > match_rate(wide, out, 0.6):
        return sorted(res, key=lambda c: c[0]), changed
    return out, 0


def align(cand_cues, ref, log):
    """Alinha cand_cues a referencia. Devolve (cues, qualidade 0..1, info)."""
    clean = [c for c in cand_cues if not is_noise_cue(c[2])] or cand_cues
    best = None
    for ratio in FPS_RATIOS:
        st = np.array([c[0] * ratio for c in clean]); en = np.array([c[1] * ratio for c in clean])
        n = max(ref.n, int(en.max() * RATE) + 4 * RATE)
        cs, ce = _impulses(st, n), _impulses(en, n)
        rs = np.pad(ref.sig_s, (0, n - ref.n)); re_ = np.pad(ref.sig_e, (0, n - ref.n))
        n2 = 1
        while n2 < 2 * n:
            n2 *= 2
        xc = np.fft.irfft(np.fft.rfft(rs, n2) * np.conj(np.fft.rfft(cs, n2)) +
                          np.fft.rfft(re_, n2) * np.conj(np.fft.rfft(ce, n2)), n2)
        ml = min(900 * RATE, n2 // 2 - 1)
        lags = np.concatenate([np.arange(0, ml + 1), np.arange(-ml, 0)])
        vals = xc[np.where(lags >= 0, lags, n2 + lags)]
        k = int(np.argmax(vals)); lag = lags[k] / RATE
        if ref.kind == "legenda":
            q = match_rate(ref, [[s * ratio + lag, e * ratio + lag, t] for s, e, t in clean])
        else:
            q = float(vals[k] / (np.median(vals) + 1e-9))
        # fps diferente de 1 so ganha com margem clara (evita falsos positivos)
        margin = 0.0 if best is None else (0.06 if ref.kind == "legenda" else 0.08)
        if best is None or q > best[0] + margin:
            best = (q, ratio, lag)
    g_q, ratio, g_off = best
    log.debug("global: fps x%.4f desvio %+.2fs coincidencia %.2f" % (ratio, g_off, g_q))

    base = [[s * ratio, e * ratio, t] for s, e, t in cand_cues]
    if ref.kind == "legenda":
        out, q, segs = _refine_dp(base, ref, g_off, g_q)
        out, fixed = _local_fix(out, ref)
        if fixed:
            q = match_rate(ref, out)
            log.debug("correcao local em %d janela(s)" % fixed)
    else:
        # audio: desvio global + fps (a divisao em trocos com audio deu falsos cortes nos testes)
        out, q, segs = [[s + g_off, e + g_off, t] for s, e, t in base], g_q, 1
    out.sort(key=lambda c: c[0])
    out = [[max(0.0, s), e, t] for s, e, t in out if e > 0.2]
    if ref.kind == "legenda":
        info = "fps x%.3f, desvio %+.1fs, %d troço(s), coincidência %.0f%%" % (ratio, g_off, segs, q * 100)
        q = q - 0.01 * (segs - 1)   # muitos trocos = encaixe forcado; penaliza na escolha
    else:
        info = "fps x%.3f, desvio %+.1fs, %d troço(s), confiança áudio %.2f" % (ratio, g_off, segs, q)
    return out, q, info


LIMIARES = {"legenda": {"rigorosa": (0.62, 0.50), "normal": (0.55, 0.45), "tolerante": (0.48, 0.40)},
            "audio": {"rigorosa": (1.45, 1.30), "normal": (1.35, 1.20), "tolerante": (1.25, 1.12)}}


def quality_label(q, kind, exig="normal"):
    good, ok = LIMIARES[kind].get(exig, LIMIARES[kind]["normal"])
    return "bom" if q >= good else ("razoável" if q >= ok else "FRACO - verificar")


def quality_text(q, kind):
    return "%.0f%%" % (q * 100) if kind == "legenda" else "%.2f" % q


# ----------------------------------------------------------------------------- fontes
CACHE_DIR = os.path.join(APP_DIR, "cache")


class Cand:
    def __init__(self, provider, lang, release, fetch, score=0.0, extra="", key=None):
        self.provider, self.lang, self.release, self._fetch, self.score, self.extra = provider, lang, release, fetch, score, extra
        self.key = key
        self.dedup = None   # hash do ficheiro (quando a fonte o da): evita testar duas vezes a mesma legenda

    def fetch(self):
        """Descarrega (ou le da cache, para nao gastar a quota diaria das fontes)."""
        path = None
        if self.key:
            path = os.path.join(CACHE_DIR, re.sub(r"[^A-Za-z0-9._-]+", "_", "%s_%s" % (self.provider, self.key))[:150] + ".srt")
            if os.path.exists(path):
                with open(path, encoding="utf-8", newline="") as f:
                    return f.read()
        text = self._fetch()
        if path:
            try:
                os.makedirs(CACHE_DIR, exist_ok=True)
                with open(path, "w", encoding="utf-8", newline="") as f:
                    f.write(text)
            except Exception:
                pass
        return text

    def __repr__(self):
        return "%s [%s] %s (%.1f)" % (self.provider, self.lang, self.release, self.score)


def rel_similarity(v, release):
    a = v.release_tokens()
    b = set(t for t in re.split(r"[ ._\-\[\]\(\)]+", (release or "").lower()) if t)
    if not b:
        return 0.0
    key = {"bluray", "brrip", "bdrip", "webrip", "web-dl", "webdl", "web", "hdtv", "720p", "1080p", "2160p", "x264", "x265", "dvdrip"}
    s = 0.0
    for t in a & b:
        s += 2.0 if t in key else (3.0 if len(t) >= 4 and t not in v.title.lower().split() else 0.5)
    fam = [{"webrip", "web-dl", "webdl", "web", "amzn", "nf", "hulu", "dsnp", "atvp", "hmax"},
           {"bluray", "blu-ray", "brrip", "bdrip", "bd", "remux"}, {"hdtv", "pdtv", "sdtv"}, {"dvdrip", "dvd"}]
    rel_txt = (release or "").lower()
    for f in fam:
        if (a & f or any(x in v.base.lower() for x in f if len(x) > 3)) and (b & f or any(x in rel_txt for x in f if len(x) > 3)):
            s += 4.0
            break
    groups_a = {v.base.split("-")[-1].lower()} if "-" in v.base else set()
    if groups_a & b:
        s += 4.0
    return s


class OpenSubtitlesOrg:
    name = "OpenSubtitles.org"
    base = "https://rest.opensubtitles.org/search"
    H = {"X-User-Agent": "TemporaryUserAgent", "User-Agent": "TemporaryUserAgent"}

    def __init__(self, log):
        self.log = log
        self.imdb_cache = {}
        self.blocked = False

    def _q(self, **kw):
        # a API exige parametros por ordem alfabetica
        path = "/".join("%s-%s" % (k, urllib.parse.quote(str(v).lower())) for k, v in sorted(kw.items()))
        st, body, _ = http(self.base + "/" + path, headers=self.H)
        if st != 200:
            self.log.debug("OS.org %s -> %s %s" % (path, st, body[:120]))
            return []
        try:
            d = json.loads(body.decode("utf-8", "replace"))
            return d if isinstance(d, list) else []
        except Exception:
            return []

    def imdb_for(self, v):
        key = v.title.lower()
        if key in self.imdb_cache:
            return self.imdb_cache[key]
        imdb = None
        try:
            d = http_json("https://api.tvmaze.com/singlesearch/shows?q=" + urllib.parse.quote(v.title))
            imdb = (d.get("externals") or {}).get("imdb")
        except Exception as e:
            self.log.debug("tvmaze: %s" % e)
        if imdb:
            imdb = imdb.replace("tt", "").lstrip("0")
        self.imdb_cache[key] = imdb
        return imdb

    def search(self, v, langs):
        res = []
        seen = set()
        try:
            h, size = oshash(v.path)
        except Exception:
            h = size = None
        for lang in langs:
            code = {"pt-PT": "por", "pt-BR": "pob"}[lang]
            items = []
            if h:
                for x in self._q(moviebytesize=size, moviehash=h, sublanguageid=code):
                    x["_hash"] = True; items.append(x)
            if v.is_episode:
                imdb = self.imdb_for(v)
                if imdb:
                    items += self._q(episode=v.episode, imdbid=imdb, season=v.season, sublanguageid=code)
                if not items:
                    items += self._q(episode=v.episode, query=v.title, season=v.season, sublanguageid=code)
            else:
                q = dict(query=v.title, sublanguageid=code)
                items += self._q(**q)
            for x in items:
                fid = x.get("IDSubtitleFile")
                if fid in seen:
                    continue
                if v.is_episode:
                    try:
                        if int(x.get("SeriesSeason", -1)) != v.season or int(x.get("SeriesEpisode", -1)) != v.episode:
                            continue
                    except ValueError:
                        continue
                if x.get("SubFormat", "srt") not in ("srt", "sub", "ass", "ssa", "txt"):
                    continue
                seen.add(fid)
                rel = x.get("MovieReleaseName") or x.get("SubFileName") or ""
                sc = rel_similarity(v, rel) + rel_similarity(v, x.get("SubFileName", ""))
                if x.get("_hash"):
                    sc += 20
                try:
                    sc += min(5.0, int(x.get("SubDownloadsCnt", 0)) / 2000.0)
                except ValueError:
                    pass
                if x.get("SubBad") not in ("0", 0, None):
                    sc -= 10
                if x.get("SubAutoTranslation") not in ("0", 0, None):
                    sc -= 30
                if x.get("SubFromTrusted") in ("1", 1):
                    sc += 2
                link = x.get("SubDownloadLink")
                enc = x.get("SubEncoding") or None
                def fetch(link=link, enc=enc):
                    st, body, hd = http(link, headers=self.H, timeout=60)
                    if st != 200:
                        raise RuntimeError("download HTTP %s" % st)
                    try:
                        raw = gzip.decompress(body)
                    except OSError:
                        raise RuntimeError("download recusado (limite diario ou captcha)")
                    if enc:
                        try:
                            return raw.decode(enc)
                        except Exception:
                            pass
                    return decode_bytes(raw)
                cd = Cand(self.name, lang, rel, fetch, sc, "hash" if x.get("_hash") else "", key=fid)
                cd.dedup = x.get("SubHash")
                res.append(cd)
        return res


class Gestdown:
    """Espelho publico do Addic7ed (series)."""
    name = "Addic7ed/Gestdown"
    api = "https://api.gestdown.info"
    LANG = {"pt-PT": ["Portuguese", "por", "pt"], "pt-BR": ["Portuguese (Brazilian)", "pt-br", "pob"]}

    def __init__(self, log):
        self.log = log
        self.show_cache = {}
        self.lang_ok = {}

    def show_id(self, title):
        k = title.lower()
        if k in self.show_cache:
            return self.show_cache[k]
        sid = None
        words = title.split()
        variants = [title, re.sub(r"(?i)^its ", "It's ", title), " ".join(w for w in words if w.lower() not in ("its", "it's", "the", "a"))]
        if len(words) > 2:
            variants.append(" ".join(words[1:3])); variants.append(" ".join(words[-2:]))
        for q in variants:
            try:
                d = http_json(self.api + "/shows/search/" + urllib.parse.quote(q), {"Accept": "application/json"})
                shows = d.get("shows") or []
                if shows:
                    shows.sort(key=lambda s: -SequenceMatcher(None, _norm(s["name"]), _norm(title)).ratio())
                    sid = shows[0]["id"]
                    break
            except Exception as e:
                self.log.debug("gestdown show %s: %s" % (q, e))
        self.show_cache[k] = sid
        return sid

    def search(self, v, langs):
        if not v.is_episode:
            return []
        sid = self.show_id(v.title)
        if not sid:
            return []
        res = []
        for lang in langs:
            names = [self.lang_ok[lang]] if lang in self.lang_ok else self.LANG[lang]
            for ln in names:
                url = "%s/subtitles/get/%s/%d/%d/%s" % (self.api, sid, v.season, v.episode, urllib.parse.quote(ln))
                try:
                    st, body, _ = http(url, {"Accept": "application/json"})
                except Exception as e:
                    self.log.debug("gestdown %s" % e); continue
                if st != 200:
                    self.log.debug("gestdown %s -> %s %s" % (ln, st, body[:100]))
                    continue
                self.lang_ok[lang] = ln
                d = json.loads(body.decode("utf-8", "replace"))
                for s in d.get("matchingSubtitles") or []:
                    if not s.get("completed", True):
                        continue
                    rel = s.get("version") or ""
                    sc = rel_similarity(v, rel) + min(3.0, (s.get("downloadCount") or 0) / 1000.0)
                    if s.get("hearingImpaired"):
                        sc -= 0.5
                    uri = s.get("downloadUri") or ("/subtitles/download/%s" % s.get("subtitleId"))
                    def fetch(uri=uri):
                        st, body, _ = http(self.api + uri, timeout=60)
                        if st != 200:
                            raise RuntimeError("download HTTP %s" % st)
                        return decode_bytes(body)
                    res.append(Cand(self.name, lang, rel, fetch, sc, key=s.get("subtitleId")))
                break
        return res


class OpenSubtitlesCom:
    name = "OpenSubtitles.com"
    api = "https://api.opensubtitles.com/api/v1"

    def __init__(self, log, cfg):
        self.log, self.cfg = log, cfg
        self.token = None

    def H(self):
        h = {"Api-Key": self.cfg["opensubtitles_com_api_key"], "Accept": "application/json", "User-Agent": UA}
        if self.token:
            h["Authorization"] = "Bearer " + self.token
        return h

    def login(self):
        if self.token or not self.cfg.get("opensubtitles_com_user"):
            return
        try:
            st, body, _ = http(self.api + "/login", self.H(), data={"username": self.cfg["opensubtitles_com_user"],
                                                                     "password": self.cfg["opensubtitles_com_pass"]})
            if st == 200:
                self.token = json.loads(body)["token"]
        except Exception as e:
            self.log.debug("os.com login %s" % e)

    def search(self, v, langs):
        self.login()
        codes = ",".join({"pt-PT": "pt-pt", "pt-BR": "pt-br"}[l] for l in langs)
        p = {"languages": codes}
        try:
            h, size = oshash(v.path); p["moviehash"] = h
        except Exception:
            pass
        if v.is_episode:
            p.update(query=v.title, season_number=v.season, episode_number=v.episode, type="episode")
        else:
            p.update(query=v.title)
            if v.year:
                p["year"] = v.year
        try:
            d = http_json(self.api + "/subtitles?" + urllib.parse.urlencode(sorted(p.items())), self.H())
        except Exception as e:
            self.log.debug("os.com %s" % e); return []
        res = []
        for it in d.get("data", []):
            a = it.get("attributes", {})
            lang = "pt-BR" if a.get("language") == "pt-BR" else "pt-PT"
            if lang not in langs or not a.get("files"):
                continue
            fid = a["files"][0]["file_id"]
            rel = a.get("release") or ""
            sc = rel_similarity(v, rel) + (20 if a.get("moviehash_match") else 0) + min(5, a.get("download_count", 0) / 2000)
            if a.get("ai_translated") or a.get("machine_translated"):
                sc -= 30
            def fetch(fid=fid):
                st, body, _ = http(self.api + "/download", self.H(), data={"file_id": fid})
                if st != 200:
                    raise RuntimeError("os.com download %s %s" % (st, body[:100]))
                link = json.loads(body)["link"]
                st, body, _ = http(link, timeout=60)
                return decode_bytes(body)
            res.append(Cand(self.name, lang, rel, fetch, sc, key=fid))
        return res


class SubDL:
    name = "SubDL"

    def __init__(self, log, cfg):
        self.log, self.cfg = log, cfg

    def search(self, v, langs):
        codes = ",".join({"pt-PT": "PT", "pt-BR": "BR_PT"}[l] for l in langs)
        p = {"api_key": self.cfg["subdl_api_key"], "film_name": v.title, "languages": codes, "subs_per_page": 30}
        if v.is_episode:
            p.update(type="tv", season_number=v.season, episode_number=v.episode)
        else:
            p.update(type="movie")
            if v.year:
                p["year"] = v.year
        try:
            d = http_json("https://api.subdl.com/api/v1/subtitles?" + urllib.parse.urlencode(p))
        except Exception as e:
            self.log.debug("subdl %s" % e); return []
        res = []
        for s in d.get("subtitles", []) or []:
            lang = "pt-BR" if "BR" in (s.get("language") or "").upper() else "pt-PT"
            if lang not in langs:
                continue
            if v.is_episode and s.get("episode") not in (None, v.episode):
                continue
            rel = s.get("release_name") or s.get("name") or ""
            url = "https://dl.subdl.com" + s.get("url", "")
            def fetch(url=url, v=v):
                st, body, _ = http(url, timeout=60)
                return pick_from_zip(body, v)
            res.append(Cand(self.name, lang, rel, fetch, rel_similarity(v, rel), key="%s_%s" % (s.get("url", ""), v.base)))
        return res


def pick_from_zip(body, v):
    z = zipfile.ZipFile(io.BytesIO(body))
    names = [n for n in z.namelist() if n.lower().endswith((".srt", ".ass", ".ssa"))]
    if v.is_episode:
        pat = re.compile(r"s0?%de0?%d(?!\d)|\b%dx0?%d\b" % (v.season, v.episode, v.season, v.episode), re.I)
        names = [n for n in names if pat.search(n)] or names
    if not names:
        raise RuntimeError("zip sem legendas")
    return decode_bytes(z.read(names[0]))


# ----------------------------------------------------------------------------- motor
class Engine:
    def __init__(self, cfg, log, progress=None, stop_flag=None):
        self.cfg, self.log = cfg, log
        self.progress = progress or (lambda i, n, msg: None)
        self.stop = stop_flag or threading.Event()
        self.providers = [OpenSubtitlesOrg(log), Gestdown(log)]
        if cfg.get("opensubtitles_com_api_key"):
            self.providers.insert(0, OpenSubtitlesCom(log, cfg))
        if cfg.get("subdl_api_key"):
            self.providers.append(SubDL(log, cfg))
        self.report = []

    def out_path(self, v, lang):
        return os.path.join(v.dir, "%s.%s.srt" % (v.base, lang))

    def run(self, folders):
        videos = []
        for f in folders:
            if os.path.isdir(f):
                vs = find_videos(f, self.cfg.get("subpastas", True))
                self.log("Pasta: %s -> %d video(s)" % (f, len(vs)))
                videos += vs
            else:
                self.log("Pasta nao existe: %s" % f, "erro")
        n = len(videos)
        for i, v in enumerate(videos, 1):
            if self.stop.is_set():
                self.log("Parado pelo utilizador.", "aviso"); break
            self.progress(i - 1, n, v.tag())
            try:
                self.process(v)
            except Exception as e:
                self.log("  ERRO inesperado em %s: %s" % (v.name, e), "erro")
                self.log.debug(traceback.format_exc())
                self.report.append((v, "erro", str(e)))
        self.progress(n, n, "concluido")
        self.write_reports()
        return self.report

    def process(self, v):
        self.log("\n%s  [%s]" % (v.tag(), v.name), "titulo")
        dur = video_duration(v)
        if dur is not None:
            self.log("  video OK, %d min" % round(dur / 60) if dur > 60 else "  AVISO: video com duracao suspeita (%ss)" % dur,
                     "info" if dur and dur > 60 else "aviso")
        has_pt = os.path.exists(self.out_path(v, "pt-PT"))
        has_br = os.path.exists(self.out_path(v, "pt-BR"))
        mode = self.cfg.get("modo_idioma", "ptpt_primeiro")
        so_melhorar = False
        if (has_pt or has_br) and not self.cfg.get("substituir"):
            if has_br and not has_pt and self.cfg.get("repescar_ptpt", True) and mode != "so_ptbr":
                self.log("  já tem PT-BR: vou só ver se já existe PT-PT com bom sincronismo")
                mode, so_melhorar = "so_ptpt", True
            else:
                ex = self.out_path(v, "pt-PT" if has_pt else "pt-BR")
                self.log("  já tem legenda (%s) - ignorado" % os.path.basename(ex))
                self.report.append((v, "já existia", os.path.basename(ex)))
                return
        order = {"ptpt_primeiro": ["pt-PT", "pt-BR"], "melhor": ["pt-PT", "pt-BR"],
                 "so_ptpt": ["pt-PT"], "so_ptbr": ["pt-BR"]}.get(mode, ["pt-PT", "pt-BR"])
        cands = [c for c in local_pt_candidates(v) if c.lang in order]
        if cands:
            self.log("  legendas PT já junto do vídeo: " + ", ".join(c.release for c in cands))
        failed = []
        for p in self.providers:
            if self.stop.is_set():
                return
            try:
                c = p.search(v, order)
                self.log.debug("%s: %d candidatos" % (p.name, len(c)))
                cands += c
            except Exception as e:
                failed.append(p.name)
                self.log.debug("%s falhou: %s" % (p.name, e))
        if not cands:
            if failed and len(failed) == len(self.providers):
                self.log("  fontes inacessíveis (%s) - verifica a ligação à internet" % ", ".join(failed), "erro")
                self.report.append((v, "sem ligação", ""))
                return
            msg = "nenhuma legenda %s encontrada nas fontes" % "/".join(order)
            self.log("  " + msg, "info" if so_melhorar else "aviso")
            self.report.append((v, "mantém PT-BR" if so_melhorar else "sem legenda", msg))
            return
        cands.sort(key=lambda c: c.score, reverse=True)
        for c in cands:
            self.log.debug("cand: %r" % c)
        self.log("  candidatas: " + ", ".join("%s %d" % (l, sum(1 for c in cands if c.lang == l)) for l in order))

        ref = ref_desc = None
        if self.cfg.get("sincronizar", True):
            ref, ref_desc = find_reference(v, self.log, self.cfg, dur)
            if ref == "AUDIO":
                self.log("  referência: áudio do vídeo (a analisar...)")
                try:
                    ref = audio_ref(v, self.log)
                except Exception as e:
                    self.log("  áudio falhou: %s" % e, "aviso"); ref = None
            elif ref is not None:
                self.log("  referência: %s (%d linhas)" % (ref_desc, len(ref)))
                ref = ref_from_cues(ref)
            else:
                self.log("  %s" % ref_desc, "aviso")
        exig = self.cfg.get("exigencia", "normal")
        kind = ref.kind if ref is not None else None

        def evaluate(c):
            try:
                text = c.fetch()
            except Exception as e:
                self.log("  %s: %s" % (c.provider, e), "aviso")
                return None
            cues = clean_ads(parse_any(text))
            if len(cues) < 20:
                self.log.debug("candidata vazia/invalida: %s" % c)
                return None
            dl, pt, br = detect_lang(cues)
            if dl in ("en", "?"):
                self.log.debug("rejeitada (idioma %s): %s" % (dl, c))
                return None
            lang = c.lang
            if dl in ("pt-PT", "pt-BR") and dl != c.lang:
                self.log("  nota: %s marcada como %s mas o texto parece %s" % (c.provider, c.lang, dl))
                lang = dl
            if ref is not None:
                out, score, info = align(cues, ref, self.log)
                if ref.kind == "audio" and quality_label(score, "audio", exig).startswith("FRACO"):
                    out, info = cues, info + " -> confiança baixa, mantido o tempo original"
                elif ref.kind == "audio" and (c.extra == "hash" or rel_similarity(v, c.release) >= 8):
                    g = re.search(r"desvio ([+-][\d.]+)s", info)
                    if g and abs(float(g.group(1))) < 1.0 and "fps x1.000" in info:
                        out, info = cues, info + " -> mesma versão do vídeo, mantido o tempo original"
                label = quality_label(score, ref.kind, exig)
            else:
                out, score, info, label = cues, None, "sem sincronização", "bom"
            r = {"c": c, "lang": lang, "out": out, "q": score if score is not None else 0.0, "info": info,
                 "label": label, "ok": label == "bom"}
            self.log("  - [%s] %s %s -> %s | %s" % (lang, c.provider, c.release[:55], info, label),
                     "info" if r["ok"] else "aviso")
            return r

        budget_per_lang = max(1, int(self.cfg.get("max_candidatas", 15)))
        results, seen, chosen = [], set(), None
        for lang in order:
            used = 0
            for c in [x for x in cands if x.lang == lang]:
                if self.stop.is_set() or used >= budget_per_lang:
                    break
                if c.dedup and c.dedup in seen:
                    continue
                if c.dedup:
                    seen.add(c.dedup)
                used += 1
                r = evaluate(c)
                if r is None:
                    continue
                results.append(r)
                if mode != "melhor" and r["ok"] and r["lang"] == lang:
                    chosen = r
                    break
            if chosen:
                break
            if mode != "melhor":
                okl = [r for r in results if r["ok"] and r["lang"] == lang]   # p.ex. mal etiquetada noutra passagem
                if okl:
                    chosen = max(okl, key=lambda r: r["q"]); break
            if mode != "melhor" and lang != order[-1]:
                tested = [r for r in results if r["lang"] == lang]
                self.log("  nenhuma %s atingiu o sincronismo mínimo (%d testada(s)) -> passo a %s" %
                         (lang, len(tested), order[order.index(lang) + 1]), "aviso")
        pool = [r for r in results if r["lang"] in order]
        if not chosen and pool:
            if mode == "melhor":
                cand = [r for r in pool if r["ok"]] or pool
                best = max(cand, key=lambda r: r["q"])
                best_pt = max([r for r in cand if r["lang"] == "pt-PT"], key=lambda r: r["q"], default=None)
                # PT-PT ganha empates (diferenca muito pequena de sincronismo)
                tie = 0.03 if kind == "legenda" else 0.05
                chosen = best_pt if best_pt and best_pt["q"] >= best["q"] - tie else best
            else:
                chosen = max(pool, key=lambda r: r["q"])   # nenhuma atingiu o minimo: a melhor que houver
        if not chosen:
            if so_melhorar:
                self.log("  nenhuma PT-PT válida; mantém-se a PT-BR existente")
                self.report.append((v, "mantém PT-BR", "PT-PT sem sincronismo mínimo"))
            else:
                self.log("  não foi possível obter uma legenda válida", "aviso")
                self.report.append((v, "sem legenda", "downloads falharam"))
            return
        if so_melhorar and not chosen["ok"]:
            self.log("  PT-PT encontrada mas sem sincronismo mínimo (%s); mantém-se a PT-BR existente" %
                     quality_text(chosen["q"], kind), "aviso")
            self._save_alternatives(v, [chosen], None, kind)
            self.report.append((v, "mantém PT-BR", "melhor PT-PT %s guardada em alternativas" % quality_text(chosen["q"], kind)))
            return
        lang = chosen["lang"]
        path = self.out_path(v, lang)
        write_srt(chosen["out"], path)
        other = self.out_path(v, "pt-BR" if lang == "pt-PT" else "pt-PT")
        if os.path.exists(other) and (self.cfg.get("substituir") or (so_melhorar and lang == "pt-PT")):
            try:
                os.replace(other, other[:-4] + ".antiga.srt.txt")   # fora do alcance do leitor, mas recuperavel
            except Exception:
                pass
        self._save_alternatives(v, results, chosen, kind)
        qual = "" if kind is None else " (sincronismo %s, %s)" % (chosen["label"], quality_text(chosen["q"], kind))
        self.log("  GRAVADA: %s%s" % (os.path.basename(path), qual), "ok" if chosen["ok"] else "aviso")
        resumo = "; ".join("%s: %d testada(s)%s" % (l, sum(1 for r in results if r["lang"] == l),
                           "" if kind is None or not any(r["lang"] == l for r in results) else
                           ", melhor %s" % quality_text(max(r["q"] for r in results if r["lang"] == l), kind))
                           for l in order)
        estado = ("ok " if chosen["ok"] else "FRACO ") + lang
        self.report.append((v, estado, "%s | %s | %s | %s" % (chosen["c"].provider, chosen["c"].release[:60], chosen["info"], resumo)))

    def _save_alternatives(self, v, results, chosen, kind):
        """Guarda a melhor candidata de cada idioma que nao foi escolhida, para comparar no leitor."""
        if not self.cfg.get("guardar_alternativas", True) or kind is None:
            return
        d = os.path.join(v.dir, "LegendasPT_alternativas")
        for lang in ("pt-PT", "pt-BR"):
            rs = [r for r in results if r["lang"] == lang and r is not chosen]
            if not rs:
                continue
            r = max(rs, key=lambda r: r["q"])
            if chosen is not None and chosen["lang"] == lang and r["q"] <= chosen["q"]:
                continue   # nao vale a pena guardar uma pior do mesmo idioma
            try:
                os.makedirs(d, exist_ok=True)
                name = "%s.%s.sinc-%s.srt" % (v.base, lang, quality_text(r["q"], kind).replace("%", "pc"))
                write_srt(r["out"], os.path.join(d, name))
                self.log("  alternativa guardada: LegendasPT_alternativas\\%s" % name)
            except Exception as e:
                self.log.debug("alternativa falhou: %s" % e)

    def write_reports(self):
        by_dir = {}
        for v, st, det in self.report:
            by_dir.setdefault(v.dir, []).append((v, st, det))
        for d, rows in by_dir.items():
            try:
                with open(os.path.join(d, "LegendasPT_relatorio.txt"), "w", encoding="utf-8-sig") as f:
                    f.write("LegendasPT %s - %s\n\n" % (VERSION, time.strftime("%Y-%m-%d %H:%M")))
                    for v, st, det in rows:
                        f.write("%-45s %-12s %s\n" % (v.tag(), st, det))
            except Exception:
                pass
        self.log("\nResumo:", "titulo")
        for v, st, det in self.report:
            self.log("  %-42s %s" % (v.tag(), st), "ok" if st.startswith("ok") or st in ("já existia", "mantém PT-BR") else "aviso")


# ----------------------------------------------------------------------------- janela
def run_gui():
    import tkinter as tk
    from tkinter import ttk, filedialog, messagebox

    cfg = load_cfg()
    root = tk.Tk()
    root.title("LegendasPT - legendas em português sincronizadas")
    root.geometry("960x720")
    root.minsize(720, 520)
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    q = queue.Queue()
    stop = threading.Event()

    top = ttk.Frame(root, padding=10); top.pack(fill="x")
    ttk.Label(top, text="1. Escolhe as pastas com os vídeos (filmes ou séries):", font=("Segoe UI", 10, "bold")).pack(anchor="w")
    lf = ttk.Frame(top); lf.pack(fill="x", pady=4)
    lb = tk.Listbox(lf, height=5, selectmode="extended", font=("Segoe UI", 9))
    lb.pack(side="left", fill="x", expand=True)
    for p in cfg.get("ultimas_pastas", []):
        if os.path.isdir(p):
            lb.insert("end", p)
    bf = ttk.Frame(lf); bf.pack(side="left", padx=6)

    def add():
        d = filedialog.askdirectory(title="Escolhe uma pasta com vídeos")
        if d:
            d = os.path.normpath(d)
            if d not in lb.get(0, "end"):
                lb.insert("end", d)
    def rem():
        for i in reversed(lb.curselection()):
            lb.delete(i)
    ttk.Button(bf, text="Adicionar pasta…", command=add).pack(fill="x")
    ttk.Button(bf, text="Remover", command=rem).pack(fill="x", pady=3)
    ttk.Button(bf, text="Limpar", command=lambda: lb.delete(0, "end")).pack(fill="x")

    ttk.Label(top, text="2. Opções:", font=("Segoe UI", 10, "bold")).pack(anchor="w", pady=(8, 0))
    of = ttk.Frame(top); of.pack(fill="x")
    v_sub = tk.BooleanVar(value=cfg["substituir"])
    v_rec = tk.BooleanVar(value=cfg["subpastas"]); v_sync = tk.BooleanVar(value=cfg["sincronizar"])
    modo_lbl = dict(MODOS); modo_key = {b: a for a, b in MODOS}
    exi_lbl = dict(EXIGENCIAS); exi_key = {b: a for a, b in EXIGENCIAS}
    v_modo = tk.StringVar(value=modo_lbl.get(cfg["modo_idioma"], MODOS[0][1]))
    v_exi = tk.StringVar(value=exi_lbl.get(cfg["exigencia"], "Normal"))
    v_max = tk.IntVar(value=int(cfg.get("max_candidatas", 15)))
    v_alt = tk.BooleanVar(value=cfg.get("guardar_alternativas", True))
    v_rep = tk.BooleanVar(value=cfg.get("repescar_ptpt", True))
    ttk.Label(of, text="Idioma:").grid(row=0, column=0, sticky="w")
    ttk.Combobox(of, textvariable=v_modo, values=[b for a, b in MODOS], state="readonly", width=58).grid(
        row=0, column=1, columnspan=3, sticky="w", pady=2)
    ttk.Label(of, text="Exigência de sincronismo:").grid(row=1, column=0, sticky="w")
    ttk.Combobox(of, textvariable=v_exi, values=[b for a, b in EXIGENCIAS], state="readonly", width=12).grid(
        row=1, column=1, sticky="w", pady=2)
    ttk.Label(of, text="Máx. candidatas a testar por idioma:").grid(row=1, column=2, sticky="e", padx=(20, 4))
    ttk.Spinbox(of, from_=1, to=40, textvariable=v_max, width=5).grid(row=1, column=3, sticky="w")
    ttk.Label(of, text="(cada candidata nova = 1 download; repetições vêm da cache)", foreground="#666").grid(
        row=2, column=1, columnspan=3, sticky="w")
    ttk.Checkbutton(of, text="Guardar a melhor alternativa do outro idioma (subpasta LegendasPT_alternativas)",
                    variable=v_alt).grid(row=3, column=0, columnspan=4, sticky="w")
    ttk.Checkbutton(of, text="Vídeos que só têm PT-BR: voltar a procurar PT-PT", variable=v_rep).grid(
        row=4, column=0, columnspan=2, sticky="w")
    ttk.Checkbutton(of, text="Substituir legendas PT já existentes", variable=v_sub).grid(row=4, column=2, columnspan=2, sticky="w", padx=20)
    ttk.Checkbutton(of, text="Sincronizar com a legenda da pasta Subs / embutida / áudio", variable=v_sync).grid(
        row=5, column=0, columnspan=2, sticky="w")
    ttk.Checkbutton(of, text="Incluir subpastas", variable=v_rec).grid(row=5, column=2, columnspan=2, sticky="w", padx=20)

    def settings():
        w = tk.Toplevel(root); w.title("Definições (opcional)"); w.grab_set()
        ttk.Label(w, text="Não é preciso nada aqui: as fontes grátis funcionam sem conta.\n"
                          "Chaves grátis dão mais resultados (OpenSubtitles.com: conta grátis = 20 downloads/dia).",
                  padding=10).grid(row=0, column=0, columnspan=2, sticky="w")
        fields = [("OpenSubtitles.com - API key", "opensubtitles_com_api_key", ""),
                  ("OpenSubtitles.com - utilizador", "opensubtitles_com_user", ""),
                  ("OpenSubtitles.com - palavra-passe", "opensubtitles_com_pass", "*"),
                  ("SubDL - API key", "subdl_api_key", "")]
        ents = {}
        for i, (lab, key, show) in enumerate(fields, 1):
            ttk.Label(w, text=lab).grid(row=i, column=0, sticky="w", padx=10, pady=3)
            e = ttk.Entry(w, width=45, show=show); e.insert(0, cfg.get(key, "")); e.grid(row=i, column=1, padx=10)
            ents[key] = e
        def ok():
            for k, e in ents.items():
                cfg[k] = e.get().strip()
            save_cfg(cfg); w.destroy()
        ttk.Button(w, text="Guardar", command=ok).grid(row=len(fields) + 1, column=1, sticky="e", padx=10, pady=10)

    rb = ttk.Frame(top); rb.pack(fill="x", pady=(10, 0))
    start_btn = ttk.Button(rb, text="3. Procurar e sincronizar legendas", width=36)
    start_btn.pack(side="left")
    stop_btn = ttk.Button(rb, text="Parar", state="disabled"); stop_btn.pack(side="left", padx=6)
    ttk.Button(rb, text="Definições…", command=settings).pack(side="right")
    ttk.Button(rb, text="Abrir registo", command=lambda: os.startfile(LOG_PATH) if os.path.exists(LOG_PATH) else None).pack(side="right", padx=6)

    pf = ttk.Frame(root, padding=(10, 0)); pf.pack(fill="x")
    pbar = ttk.Progressbar(pf, mode="determinate"); pbar.pack(fill="x")
    plab = ttk.Label(pf, text="Pronto."); plab.pack(anchor="w")

    tf = ttk.Frame(root, padding=10); tf.pack(fill="both", expand=True)
    txt = tk.Text(tf, wrap="word", font=("Consolas", 9), state="disabled")
    sb = ttk.Scrollbar(tf, command=txt.yview); txt.configure(yscrollcommand=sb.set)
    txt.pack(side="left", fill="both", expand=True); sb.pack(side="right", fill="y")
    txt.tag_config("ok", foreground="#1a7f37"); txt.tag_config("aviso", foreground="#b35900")
    txt.tag_config("erro", foreground="#c62828"); txt.tag_config("titulo", font=("Consolas", 9, "bold"))

    def sink(msg, level):
        q.put(("log", msg, level))

    def prog(i, n, msg):
        q.put(("prog", i, n, msg))

    def worker(folders):
        try:
            log = Log(sink)
            Engine(cfg, log, prog, stop).run(folders)
        except Exception as e:
            q.put(("log", "ERRO: %s" % e, "erro"))
        q.put(("done",))

    def start():
        folders = list(lb.get(0, "end"))
        if not folders:
            messagebox.showinfo("LegendasPT", "Adiciona pelo menos uma pasta (botão «Adicionar pasta…»).")
            return
        try:
            mx = max(1, min(40, int(v_max.get())))
        except Exception:
            mx = 15
        cfg.update(modo_idioma=modo_key.get(v_modo.get(), "ptpt_primeiro"), exigencia=exi_key.get(v_exi.get(), "normal"),
                   max_candidatas=mx, guardar_alternativas=v_alt.get(), repescar_ptpt=v_rep.get(),
                   substituir=v_sub.get(), subpastas=v_rec.get(), sincronizar=v_sync.get(),
                   ultimas_pastas=folders)
        save_cfg(cfg)
        txt.configure(state="normal"); txt.delete("1.0", "end"); txt.configure(state="disabled")
        stop.clear(); start_btn.configure(state="disabled"); stop_btn.configure(state="normal")
        threading.Thread(target=worker, args=(folders,), daemon=True).start()

    start_btn.configure(command=start)
    stop_btn.configure(command=lambda: (stop.set(), plab.configure(text="A parar depois do vídeo atual…")))

    def pump():
        try:
            while True:
                m = q.get_nowait()
                if m[0] == "log":
                    txt.configure(state="normal"); txt.insert("end", m[1] + "\n", m[2]); txt.see("end"); txt.configure(state="disabled")
                elif m[0] == "prog":
                    _, i, n, msg = m
                    pbar.configure(maximum=max(n, 1), value=i)
                    plab.configure(text="%d/%d  %s" % (min(i + 1, n), n, msg) if i < n else "Concluído: %d vídeo(s)." % n)
                elif m[0] == "done":
                    start_btn.configure(state="normal"); stop_btn.configure(state="disabled")
        except queue.Empty:
            pass
        root.after(150, pump)

    pump()
    if len(sys.argv) > 1 and sys.argv[1] == "--auto-gui":
        if "--substituir" in sys.argv:
            v_sub.set(True)
        if any(os.path.isdir(p) for p in sys.argv[2:]):
            lb.delete(0, "end")
        for p in sys.argv[2:]:
            if os.path.isdir(p) and p not in lb.get(0, "end"):
                lb.insert("end", os.path.normpath(p))
        root.after(800, start)
    root.mainloop()


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--auto":
        ap = argparse.ArgumentParser()
        ap.add_argument("--auto", nargs="+")
        ap.add_argument("--substituir", action="store_true")
        ap.add_argument("--sem-ptbr", action="store_true")
        ap.add_argument("--modo", choices=[a for a, b in MODOS])
        ap.add_argument("--exigencia", choices=[a for a, b in EXIGENCIAS])
        ap.add_argument("--max", type=int)
        a = ap.parse_args()
        cfg = load_cfg()
        cfg["substituir"] = a.substituir
        if a.sem_ptbr:
            cfg["modo_idioma"] = "so_ptpt"
        if a.modo:
            cfg["modo_idioma"] = a.modo
        if a.exigencia:
            cfg["exigencia"] = a.exigencia
        if a.max:
            cfg["max_candidatas"] = a.max
        Engine(cfg, Log()).run(a.auto)
    else:
        run_gui()


if __name__ == "__main__":
    main()
