"""Recognise the hand from one game frame (1920x1080 client, OpenCV BGR).

Frame in, result out: this module never captures screens, touches the mouse or
keyboard, imports GUI libraries, or writes to disk.  It is a port of the
upstream ``recog.py`` hand recogniser; upstream fed it RGB frames loaded with
PIL, while here the input is the BGR ``numpy`` frame an ok-script task already
has.  The OpenCV colour conversions use the BGR constants accordingly.

Ranks: ``TM_CCOEFF_NORMED`` template matching against the thresholded glyph
templates in ``assets/cardgame/templates`` (relative to the repository root).
A low-confidence binary match is retried against the original grayscale
corner, so dim or anti-aliased strokes above the binary threshold can still be
read instead of becoming an uncertain hand.  Suits: colour of the centre icon:
gold=M moon, red=R rose, blue=S snow, green=F feather.  Card ids are
``<rank><suit>`` (e.g. ``AM``, ``TS``).
"""
import functools
import os

import cv2
import numpy as np

_HERE = os.path.dirname(os.path.abspath(__file__))
_ROOT = os.path.dirname(os.path.dirname(_HERE))
TPL = os.path.join(_ROOT, "assets", "cardgame", "templates")
CW = 110  # card width in px
GLYPH, GLYPH_FRAME = (40, 36), (1080, 1920)  # rank glyph h, w; frame h, w (BGR, 3 channels)
RANKS = "A23456789TJQK"  # templates() fails unless every rank has a usable template

# Card count seen when no card was raised.  Raised cards can fool the width
# rule, so the next read retries with this count.  Kept as a one-element list
# for compatibility with the upstream module-level cache.
LAST_N = [None]


def load(path):
    """Read an image from a caller-supplied path as an OpenCV BGR frame.

    np.fromfile + cv2.imdecode keeps non-ASCII Windows paths working (cv2.imread
    returns None for them).  Frames captured live by an ok-script task should be
    passed straight to :func:`read_hand`; this helper is only for saved images.
    """
    buf = np.fromfile(path, np.uint8)
    return cv2.imdecode(buf, cv2.IMREAD_COLOR) if buf.size else None


def cards(a, n_fix=None, band=None):
    """Return a list of ``(left, top)`` for each hand card, left to right."""
    return _layout(_hand_band(a) if band is None else band, n_fix)


def _hand_band(a):
    """Return the full-width greyscale rows used by the hand detector.

    Keeping all rows from y=650 down lets ``card_top`` verify card bodies that
    extend below the initial search band.  The minimum of the three BGR
    channels is the same brightness measure as ``a.min(2)`` in the old port.
    """
    rgb = a[650:]
    return np.minimum(np.minimum(rgb[..., 0], rgb[..., 1]), rgb[..., 2])


def _layout(g, n_fix=None):
    """Lay out cards on the supplied greyscale image, optionally forcing a count."""
    band = g[:350, 300:1700] > 215
    col = band.sum(0)
    xs = np.where(col > 60)[0]
    if len(xs) == 0:
        return []
    x0, x1 = xs.min() + 300, xs.max() + 300
    span = x1 - x0 + 1
    n = round(span / CW)
    pitch = CW
    if span - n * CW > 10:  # 9+ cards overlap: same width, last card full, others closer together
        n += 1
    if n_fix:
        n = n_fix
    if n > 1 and (span - n * CW < -10 or span - n * CW > 10):
        pitch = (span - CW) / (n - 1)  # n == 1 has no pitch
    out = []
    for i in range(n):
        left = int(round(x0 + i * pitch))
        out.append((int(left), card_top(g, left)))
    return out


def card_top(g, l):
    """Top edge = start of a mostly-bright stretch >=60px in the card's top margin columns."""
    # g starts at frame row 650.  Use the inside of the glyph corner rather
    # than its outer edge: raised cards shift that edge during a deal.
    cols = (g[:350, l + 52:l + 83] > 215).mean(1) > 0.8  # rows where top band is white
    run = 0
    for y, v in enumerate(cols):
        run = run + 1 if v else 0
        if run >= 4:  # top margin row band found; verify card body below is mostly bright
            y0 = y - 3
            if (g[y0:y0 + 150, l + 8:l + 100] > 200).mean() > 0.5:
                return 650 + y0
            run = 0
    return 808


def glyph(a, l, t):
    """Return the 40x36 thresholded rank glyph image, or a wrong-shaped array if cut off."""
    c = a[t + 6:t + 46, l + 6:l + 42]
    if c.shape[:2] != GLYPH:
        # cut off (cvtColor asserts on empty): callers check the shape
        return np.zeros(c.shape[:2], np.uint8)
    g = cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)
    return (g < 110).astype(np.uint8) * 255


def _glyph_gray(a, l, t):
    """Return the 40x36 grayscale rank corner, or ``None`` if it is cut off."""
    c = a[t + 6:t + 46, l + 6:l + 42]
    if c.shape[:2] != GLYPH:
        return None
    return cv2.cvtColor(c, cv2.COLOR_BGR2GRAY)


def suit(a, l, t):
    """Return ``(suit_letter, confidence)`` from the coloured centre icon (``'?'`` if absent)."""
    reg = a[t + 50:t + 135, l + 12:l + 98]
    hsv = cv2.cvtColor(reg, cv2.COLOR_BGR2HSV)
    m = (hsv[..., 1] > 90) & (hsv[..., 2] > 60)
    k, conf = "?", 0.0
    if m.sum() >= 40:
        h = hsv[..., 0][m].astype(int)  # 0..179
        votes = dict(R=((h < 8) | (h > 165)).sum(), M=((h >= 12) & (h <= 32)).sum(),
                     F=((h >= 40) & (h <= 90)).sum(), S=((h >= 95) & (h <= 130)).sum())
        k = max(votes, key=votes.get)
        conf = round(votes[k] / max(1, m.sum()), 2)
        if conf >= 0.6:
            return k, conf

    # Some in-game suit icons (notably the green feather) have saturation
    # around 70, below the strict mask above.  Use the chromatic-leading mask
    # as a fallback; it rejects the neutral card background without accepting
    # low-saturation noise as a suit.
    area = reg.astype(np.int16)
    b, g, r = cv2.split(area)
    counts = sorted((int(mask.sum()), name) for mask, name in (
        ((r - b > 38) & (r - g > 37), "R"),
        ((g - r > 21) & (g - b > 7), "F"),
        ((b - r > 28) & (b - g > 17), "S"),
        ((r - b > 40) & (g - b > 25) & (r - g < 60), "M"),
    ))
    count, name = counts[-1]
    if count < 400 or count <= 1.4 * counts[-2][0]:
        return k, conf
    relaxed = (hsv[..., 1] > 45) & (hsv[..., 2] > 60)
    h = hsv[..., 0][relaxed].astype(int)
    votes = dict(R=((h < 8) | (h > 165)).sum(), M=((h >= 12) & (h <= 32)).sum(),
                 F=((h >= 40) & (h <= 90)).sum(), S=((h >= 95) & (h <= 130)).sum())
    share = votes[name] / max(1, h.size)
    if h.size < 40 or share < 0.6:
        return k, conf
    return name, round(float(share), 2)


@functools.lru_cache(maxsize=4)
def _templates_at(folder):
    """Load one template folder once; failed validation is never cached."""
    out = {}
    names = os.listdir(folder) if os.path.isdir(folder) else []
    for f in names:
        if f.endswith(".png"):
            # cv2.imread returns None for non-ASCII paths on Windows (e.g. a folder
            # named 桌面), which later fails matchTemplate with (-215) !_templ.empty();
            # decode from bytes instead.
            buf = np.fromfile(os.path.join(folder, f), np.uint8)
            t = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE) if buf.size else None  # imdecode raises on 0 bytes
            # A one-colour template has no features and TM_CCOEFF_NORMED scores it 1.0 against anything.
            if t is not None and t.shape == GLYPH and t.min() < t.max():
                out.setdefault(f.split("_")[0], []).append(t)
    # A missing rank is never reported as '?': its cards match the nearest other rank with high confidence.
    missing = [r for r in RANKS if r not in out]
    if missing:
        raise SystemExit(f'模板缺失：缺少点数 {" ".join(missing)} 的可用模板（{folder}），请重新下载安装')
    return out


def templates():
    """Load and validate the shipped rank glyph templates, keyed by rank in RANKS.

    The PNGs do not change during a run.  Caching by folder avoids decoding and
    validating all rank templates for every hand/selection scan; a missing or
    invalid template raises before anything is cached.
    """
    return _templates_at(os.path.abspath(TPL))


_RANK_RETRY_BELOW = 0.68
_RANK_SCALES = (0.95, 1.0, 1.05)


def _rank_dog(gray):
    """Local structural signal for a thresholded glyph (kept import-free for hygiene)."""
    base = cv2.GaussianBlur(gray.astype(np.float32), (0, 0), 1.0)
    return base - cv2.GaussianBlur(base, (0, 0), 4.0)


def _rank_robust_score(g, dog_g, template):
    """Raw correlation constrained by the same glyph's edge response."""
    best = -1.0
    for scale in _RANK_SCALES:
        if scale == 1.0:
            raw_t = template
        else:
            raw_t = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
        if raw_t.shape[0] > g.shape[0] or raw_t.shape[1] > g.shape[1]:
            continue
        raw = cv2.matchTemplate(g, raw_t, cv2.TM_CCOEFF_NORMED)
        dog_t = _rank_dog(raw_t)
        dog = cv2.matchTemplate(dog_g, dog_t, cv2.TM_CCOEFF_NORMED)
        if raw.shape != dog.shape:
            continue
        combined = np.minimum(np.nan_to_num(raw, nan=0.0), np.nan_to_num(dog, nan=-1.0, neginf=-1.0))
        best = max(best, float(combined.max()))
    return max(0.0, best)


_RANK_GRAY_MIN_STD = 1.0
_RANK_GRAY_ACCEPT = 0.80
_RANK_MARGIN = 0.15


def _rank_gray_scores(gray, tpls):
    """Score the unthresholded corner, where dim strokes still carry their shape.

    ``TM_CCOEFF_NORMED`` ignores a positive brightness scale/offset, so the
    same shipped templates work on low-contrast glyphs that ``glyph()`` turns
    into a blank (or badly eroded) binary image.  A featureless or noise-only
    corner has no usable glyph shape: reject constants explicitly and require
    a clear winner before these scores are allowed to replace the binary one.
    """
    if not isinstance(gray, np.ndarray) or gray.shape != GLYPH:
        return None
    dark = 255.0 - gray.astype(np.float32)
    if float(dark.std()) < _RANK_GRAY_MIN_STD:
        return None
    g = cv2.copyMakeBorder(dark, 4, 4, 4, 4, cv2.BORDER_CONSTANT)
    out = {}
    for r, lst in tpls.items():
        best = 0.0
        for template in lst:
            for scale in _RANK_SCALES:
                if scale == 1.0:
                    t = template.astype(np.float32)
                else:
                    t = cv2.resize(template, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA).astype(np.float32)
                if t.shape[0] > g.shape[0] or t.shape[1] > g.shape[1]:
                    continue
                raw = cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED)
                best = max(best, float(np.nan_to_num(raw, nan=0.0, posinf=0.0, neginf=0.0).max()))
        out[r] = best
    return out


def rank(gl, tpls, gray=None):
    """Return ``(rank, confidence)``.  Confidence is lifted to 0.85 when the winner is clearly ahead.

    ``gray`` is the optional unthresholded corner.  When the binary match is
    uncertain, a clear grayscale winner is merged in before the final margin
    check; without ``gray`` the historical binary-only behaviour is kept.
    """
    g = cv2.copyMakeBorder(gl, 4, 4, 4, 4, cv2.BORDER_CONSTANT)
    sc = {r: max(float(cv2.matchTemplate(g, t, cv2.TM_CCOEFF_NORMED).max()) for t in lst) for r, lst in tpls.items()}
    if sc and max(sc.values()) < _RANK_RETRY_BELOW:
        # Ordinary matching handles normal frames; a thresholded glyph with
        # slightly different stroke thickness retries the binary shape with a
        # high-pass constraint at nearby scales.
        dog_g = _rank_dog(g)
        sc = {r: max(_rank_robust_score(g, dog_g, t) for t in lst) for r, lst in tpls.items()}
    if sc and max(sc.values()) < _RANK_GRAY_ACCEPT and gray is not None:
        # Dim/anti-aliased strokes can be erased by the fixed 110 threshold.
        # The grayscale corner keeps them, so use it only as a fallback and
        # only when it identifies one rank clearly; otherwise the original
        # low-confidence result is returned and the runner keeps its safety stop.
        gray_sc = _rank_gray_scores(gray, tpls)
        if gray_sc:
            gs = sorted(gray_sc.items(), key=lambda kv: -kv[1])
            gbest, gscore = gs[0]
            gsecond = gs[1][1] if len(gs) > 1 else 0.0
            if gscore >= _RANK_GRAY_ACCEPT and gscore - gsecond >= _RANK_MARGIN:
                sc = {r: max(score, gray_sc.get(r, 0.0)) for r, score in sc.items()}
    if not sc:
        return "?", 0.0
    top = sorted(sc.items(), key=lambda kv: -kv[1])
    best, score = top[0]
    second = top[1][1] if len(top) > 1 else 0
    if score >= 0.65 and score - second >= _RANK_MARGIN:
        score = max(score, 0.85)
    return best, round(score, 2)


_RAISED_RANK_ACCEPT = 0.88
_RAISED_RANK_MARGIN = 0.10


def _rank_raised(a, l, base, tpls):
    """Read a raised card's rank, whose glyph stays near the flat row.

    The white top edge of a raised card moves up, while its printed corner can
    remain at roughly the same height in the frame.  Cropping relative to the
    moved edge therefore cuts the bottom off the glyph.  Try a small window of
    corner positions around the flat row (and slightly left of the detected
    edge); accept only a strong, separated rank found across that window.
    """
    best = {}
    for dx in range(-8, 1):
        for top in range(base - 8, base + 5):
            g = glyph(a, l + dx, top)
            if g.shape != GLYPH:
                continue
            r, score = rank(g, tpls, _glyph_gray(a, l + dx, top))
            if score > best.get(r, 0.0):
                best[r] = score
    ordered = sorted(best.items(), key=lambda kv: -kv[1])
    if not ordered:
        return "?", 0.0
    r, score = ordered[0]
    second = ordered[1][1] if len(ordered) > 1 else 0.0
    if score >= _RAISED_RANK_ACCEPT and score - second >= _RAISED_RANK_MARGIN:
        return r, score
    return "?", 0.0


def _check_raised(a, band, layout, at):
    """Reject false tops on bright scenery only when the normal row is unambiguous."""
    if len(layout) < 5:
        return layout
    base = max(t for _, t in layout)
    if all(base - t <= 15 for _, t in layout):
        return layout
    row = sorted(t for _, t in layout)[len(layout) // 2]
    if base - row > 3 or sum(abs(t - row) <= 3 for _, t in layout) * 2 <= len(layout):
        return layout

    def white_top(l, t):
        y = t - 650
        return (band[y:y + 40, l + 8:l + 83] > 200).mean()

    checked = []
    for l, t in layout:
        # A real raised card still has a white top and a readable corner.
        if (row - t > 15 and at(l, t)[1] < .8 and white_top(l, t) < .5
                and white_top(l, row) >= .7 and at(l, row)[1] >= .8
                and suit(a, l, row)[1] >= .6):
            t = row
        checked.append((l, t))
    return checked


def read_hand(a):
    """Recognise one BGR frame of shape ``(1080, 1920, 3)``.

    Returns a left-to-right list of dicts with keys ``card``, ``rank_conf``,
    ``suit_conf``, ``x``, ``y`` and ``selected``.  ``[]`` means the frame could
    not be read (wrong size, no cards, or a card glyph cut off by the frame):
    the caller should grab a new frame.  Missing/invalid rank templates raise
    ``SystemExit`` via :func:`templates`.
    """
    tpls = templates()
    res = []
    if not isinstance(a, np.ndarray) or a.shape != GLYPH_FRAME + (3,):
        return []
    band = _hand_band(a)
    cs = cards(a, band=band)
    ranks = {}

    def at(l, t):
        if (l, t) not in ranks:
            g = glyph(a, l, t)
            ranks[l, t] = rank(g, tpls, _glyph_gray(a, l, t)) if g.shape == GLYPH else ("?", 0)
        return ranks[l, t]

    # Nine and ten cards occupy the same tray.  During a deal the width rule
    # may see only the leading nine outlines; compare the rank glyphs at both
    # spacings before deciding which cards are raised or dropping the hand.
    if len(cs) == 9:
        ten = _layout(band, 10)

        def quality(layout):
            return sum(at(*pos)[1] for pos in layout) / len(layout)

        if quality(ten) > quality(cs):
            cs = ten
        # Extra hand slots narrow the same tray. Only change spacing on a
        # flat hand with every new corner independently legible.
        if min(at(*p)[1] for p in cs) < .8:
            for count in (11, 12):
                candidate = _layout(band, count)
                if (all(803 <= y <= 814 for _, y in candidate)
                        and all(at(*p)[1] >= .8 for p in candidate)
                        and all(suit(a, *p)[1] >= .6 for p in candidate)):
                    cs = candidate
                    break
            else:
                # At the wrong spacing even a raised card may be missed.
                # Retain the last confirmed layout only if it shows movement.
                if LAST_N[0] in (11, 12):
                    candidate = _layout(band, LAST_N[0])
                    if any(y < 790 for _, y in candidate):
                        cs = candidate
    cs = _check_raised(a, band, cs, at)
    base = max(t for l, t in cs) if cs else 0
    raised = any(base - t > 15 for l, t in cs)
    if not raised:
        LAST_N[0] = len(cs)
    elif LAST_N[0] and LAST_N[0] != len(cs):
        cs = _check_raised(a, band, _layout(band, LAST_N[0]), at)
        base = max(t for l, t in cs) if cs else 0
    for l, t in cs:
        r, rs = at(l, t)
        selected = bool(base - t > 15)
        if selected and rs < .8:
            r, rs = _rank_raised(a, l, base, tpls)
        if r == "?":
            return []  # drop the whole hand, never a guessed or partial one
        s, ss = suit(a, l, t)
        res.append(dict(card=r + s, rank_conf=rs, suit_conf=ss, x=l + CW // 2, y=t + 90,
                        selected=selected))
    return res


def edge_selection(a, before):
    """Which confirmed cards are raised, from the strip just above each card's lower edge.

    The strip (old y + 56..64, x - 10..x + 20) is the part of card i its
    right neighbour never covers: a card in place shows white there, a raised
    card shows the table.  Anything in between (still moving) returns None.
    """
    out = set()
    for i, old in enumerate(before, 1):
        if old["selected"]:
            return None
        band = a[old["y"] + 56:old["y"] + 64, old["x"] - 10:old["x"] + 20]
        if band.shape[:2] != (8, 30):
            return None
        white = np.all(band > 200, axis=2).mean()
        if white < .1:
            out.add(i)
        elif white < .6:
            return None
    return out


def checked_selection(a, current, before, *, tpls=None):
    """Corner check, falling back to the lower-edge check when the layout was lost."""
    got = _checked_selection(a, current, before, tpls=tpls)
    if got is LOST:
        return edge_selection(a, before)
    if (got is None and before and len(before) >= 2
            and before[1]["x"] - before[0]["x"] < 100
            and len(current) == len(before) and a.shape[:2] == GLYPH_FRAME):
        # Tight hand: a raised card's corner can be covered by the next
        # raised card.  Accept only when the reader's flags and every
        # card's lower edge agree.
        edge = edge_selection(a, before)
        if edge is not None and edge == {i for i, c in enumerate(current, 1) if c["selected"]}:
            return edge
    return got


LOST = object()  # _checked_selection: the reader lost the hand layout


def _checked_selection(a, current, before, *, tpls=None):
    """Verify vertical movement against the confirmed hand, never the desired move.

    Returns None on an ambiguous frame: the caller must rescan without clicking.
    """
    if not before or a.shape[:2] != GLYPH_FRAME:
        return None
    if len(current) != len(before):
        return LOST
    if any(abs(o["x"] - n["x"]) > 12 for o, n in zip(before, current)) and not any(o["selected"] for o in before):
        return LOST
    if tpls is None:
        tpls = templates()
    selected = set()
    for i, (old, now) in enumerate(zip(before, current), 1):
        if old["selected"] or abs(old["x"] - now["x"]) > 12:
            return None
        normal = old["y"] - 90
        top = now["y"] - 90
        expected = old["card"]
        left = now["x"] - CW // 2

        def matches(y):
            # Raised cards expand slightly, shifting the left corner a few pixels.
            original_left = old["x"] - CW // 2
            xs = (left, original_left, left - 5, left + 5)
            if y < normal - 15:
                # The raised card grows around its original centre (110 -> 126).
                xs += (original_left - 8,)
            for x in dict.fromkeys(xs):
                if x == left and y == top:
                    r, score = now["card"][0], now["rank_conf"]
                else:
                    g = glyph(a, x, y)
                    if g.shape != GLYPH:
                        continue
                    r, score = rank(g, tpls, _glyph_gray(a, x, y))
                if (score < .8 or r != expected[0]) and y < normal - 15:
                    # Raised cards are about 1.14x larger in the 1080p capture.
                    corner = a[y:y + 55, x:x + 52]
                    if corner.shape[:2] == (55, 52):
                        scaled = cv2.resize(corner, (46, 48))
                        g = glyph(scaled, 0, 0)
                        r, score = rank(g, tpls, _glyph_gray(scaled, 0, 0))
                if score >= .8 and r == expected[0]:
                    # Overlap can obscure the suit.  A clear contradiction is unsafe.
                    if y == top:
                        s, confidence = now["card"][-1], now["suit_conf"]
                    else:
                        s, confidence = suit(a, left, y)
                    return confidence < .6 or s == expected[1]
            return False

        if abs(normal - top) <= 15:
            if not matches(top):
                # An unreadable corner on an unmoved card need not block the
                # whole hand.  Confirm its exposed edge and suit instead.
                if (abs(normal - top) > 3 or now["rank_conf"] >= .8
                        or now["suit_conf"] < .6 or now["card"][-1] != expected[1]):
                    return None
                x = old["x"]
                band = a[normal - 48:normal + 35, x - 10:x + 18]
                if band.shape[:2] != (83, 28):
                    return None
                white = np.all(band > 200, axis=2)
                if white[:40].mean() > .25 or white[48:].mean() < .70:
                    return None
            continue
        if top > normal:
            return None
        up, down = matches(top), matches(normal)
        # A lit action button can sit above the raised card.  Verify the
        # expected corner at the actual raised row, never the button itself.
        if not up and normal - top > 90:
            up = matches(normal - 67)
        if up == down:
            return None
        if up:
            selected.add(i)
    return selected
