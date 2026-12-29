"""Which line of a subtitle file goes with which moment of a video, going only by times.

A subtitle file next to a video is often from another release: later by a few seconds, at PAL speed, or of another cut,
with a scene the video lacks or without one it has. The video's own subtitles say when each line really appears, even
when they are pictures nobody can read. This follows the file through the film: each stretch of it is a number of
seconds away from the video, and that number changes only where a scene was cut or added. A stretch the video has
nothing for gets no place at all.
"""
from __future__ import annotations

import bisect
import math
from statistics import median

WINDOW_MS = 300             # a file line and a video line this close together are the same line
SEARCH_MS = 20 * 60_000     # the largest difference looked for around each stretch of the file
BIN_MS = 200                # differences are counted in steps this long
STRETCH_MS = 5 * 60_000     # each stretch of the file this long names differences worth trying
RATES = (1.0, 25025 / 24000, 24000 / 25025)  # same speed; the video is slower than the file (a PAL file); it is faster
# Evidence is the natural log of the odds. What each change has to be worth, so chance can't pay for it:
JUMP = 10.0                 # a scene cut or added: another difference from here on
DRIFT, DRIFT_MS = 2.5, 600  # a step to a difference this close by
LEAVE = 8.0                 # lines the video doesn't have
TRIED = 40                  # so many differences are followed through the film, those with the most behind them
# A match needs this much evidence, and this much for each line of the file. Real pairs give 0.17 to 2 for each line,
# another film's subtitles at most 0.1.
ENOUGH, ENOUGH_EACH = 25.0, 0.14
SMOOTH_MS = 3 * 60_000      # within a stretch the difference is measured again this often
EDGE_MS = 60_000            # how far past its last line a stretch still counts
ALWAYS = 2 ** 53 - 1
FEWEST = 20                 # lines on either side; with fewer there is nothing to go by


def fit_times(file_ms: list[int], video_ms: list[int]) -> dict | None:
    """Where the file's lines belong in the video, or None when the two can't be lined up. `pieces`: stretches of the
    file, each with points [time in the file, what to add to it]; a time in none of them has no place in the video."""
    file_ms, video_ms = sorted(set(file_ms)), sorted(set(video_ms))
    if len(file_ms) < FEWEST or len(video_ms) < FEWEST:
        return None
    best = None
    for rate in RATES:
        found = _follow([round(c * rate) for c in file_ms], video_ms)
        if found and (best is None or found[0] > best[0] + 5):
            best = (*found, rate)
        if found and (slope := _slope(file_ms, found[1], rate)):  # a steady drift of its own: follow it whole
            again = _follow([round(c * slope) for c in file_ms], video_ms)
            if again and again[0] > best[0] + 5:
                best = (*again, slope)
        if best and best[2] >= 0.8 and sum(o is not None for o in best[1]) * 2 >= len(file_ms):
            break
    if best is None or best[0] < max(ENOUGH, ENOUGH_EACH * len(file_ms)):
        return None
    score, path, share, chance, rate = best
    return {"pieces": _pieces(file_ms, video_ms, path, rate), "share": round(share, 3), "chance": round(chance, 3),
            "score": round(score, 1), "rate": rate}


def _slope(file_ms: list[int], path: list, rate: float) -> float | None:
    """The speed that a path of small steps in one direction really stands for, when it isn't the one it was tried at."""
    run, best = [], []
    for c, o in zip(file_ms, path):
        if o is None:
            continue
        if run and abs(o - run[-1][1]) > DRIFT_MS:
            run = []
        run.append((c, o))
        if len(run) > len(best):
            best = run
    if len(best) < FEWEST:
        return None
    mean_t, mean_o = sum(t for t, _ in best) / len(best), sum(o for _, o in best) / len(best)
    spread = sum((t - mean_t) ** 2 for t, _ in best)
    slope = sum((t - mean_t) * (o - mean_o) for t, o in best) / spread if spread else 0.0
    return rate + slope if abs(slope) * (best[-1][0] - best[0][0]) > DRIFT_MS and 0.9 < rate + slope < 1.1 else None


def _follow(lines: list[int], video: list[int]) -> tuple | None:
    """The best way through the film at one speed: (evidence, each line's difference or None, share of lines that meet
    one of the video's, share that would by chance)."""
    n = len(lines)
    covered, end = 0, video[0] - WINDOW_MS
    edges = []  # where the times close to one of the video's lines start and end: an odd number of these before a time
    for t in video:  # means it is close to one
        covered += t + WINDOW_MS - max(end, t - WINDOW_MS)
        if edges and t - WINDOW_MS <= edges[-1]:
            edges[-1] = t + WINDOW_MS + 1
        else:
            edges += (t - WINDOW_MS, t + WINDOW_MS + 1)
        end = t + WINDOW_MS
    chance = min(0.9, max(0.01, covered / (video[-1] - video[0] + 2 * WINDOW_MS)))
    offsets = _differences(lines, video, chance)
    if not offsets:
        return None
    before = bisect.bisect_right
    hit = [[before(edges, c + o) & 1 for c in lines] for o in offsets]
    share = max(0.4, min(0.9, chance + 0.2))
    for _ in range(2):
        kept = _worth_trying(offsets, hit, share, chance)
        if not kept:
            return None
        offsets, hit = [offsets[k] for k in kept], [hit[k] for k in kept]
        score, path = _best_path(lines, offsets, hit, share, chance)
        on = [i for i in range(n) if path[i] is not None]
        if not on:
            return None
        measured = sum(hit[path[i]][i] for i in on) / len(on)
        share = max(chance + 0.05, min(0.95, measured))
    return score, [None if k is None else offsets[k] for k in path], measured, chance


def _worth_trying(offsets: list[int], hit: list[list[int]], share: float, chance: float) -> list[int]:
    """One that no stretch of the file speaks for by more than a jump costs can't be part of the answer."""
    good, bad = math.log(share / chance), math.log((1 - share) / (1 - chance))
    gains = []
    for row in hit:
        most = run = 0.0
        for h in row:
            if h:
                run += good
                if run > most:
                    most = run
            elif run:
                run = run + bad if run + bad > 0.0 else 0.0
        gains.append(most)
    best = sorted((k for k, g in enumerate(gains) if g > JUMP), key=lambda k: -gains[k])[:TRIED]
    return sorted({*best, *(k for k, g in enumerate(gains) if g > DRIFT and any(
        abs(offsets[k] - offsets[j]) <= DRIFT_MS for j in best[:TRIED // 2]))})


def _differences(lines: list[int], video: list[int], chance: float) -> list[int]:
    """The differences many lines share, over the whole file and around each stretch of it."""
    found, reach = set(), SEARCH_MS // BIN_MS

    def counted(some):
        bins = [0] * (2 * reach + 3)  # bin b is at b + reach + 1, with an empty one on either side
        for c in some:
            back = c - (reach + 1) * BIN_MS
            for r in video[bisect.bisect_left(video, c - SEARCH_MS):bisect.bisect_right(video, c + SEARCH_MS)]:
                bins[(r - back) // BIN_MS] += 1
        return bins

    def name(some, bins, most):
        usual = len(some) * chance
        least = max(1, usual + 3 * max(1, usual) ** 0.5)  # fewer: as often as any difference gives by chance
        near = [(-(a + b + c), abs(k), k) for k, (a, b, c) in enumerate(zip(bins, bins[1:], bins[2:]), -reach)
                if b and a + b + c >= least]
        taken = []
        for _, _, b in sorted(near):
            if all(abs(b - o) > 1 for o in taken):
                taken.append(b)
                close = [r - c for c in some for r in video[bisect.bisect_left(video, c + (b - 1) * BIN_MS):
                                                            bisect.bisect_left(video, c + (b + 2) * BIN_MS)]]
                found.add(round(median(close) / 100) * 100)
                if len(taken) == most:
                    break

    # Counted once for each half stretch: the stretches and the whole file are sums of those. (Counting every pair again
    # for each took seconds a film on a fast machine.)
    half = STRETCH_MS // 2
    nothing = counted([])
    whole, before, bins_before = nothing, [], nothing
    for start in range(lines[0], lines[-1] + 1 + half, half):
        some = lines[bisect.bisect_left(lines, start):bisect.bisect_left(lines, start + half)]
        bins = counted(some) if some else nothing
        if len(before) + len(some) >= 6 and start > lines[0]:
            name(before + some, [a + b for a, b in zip(bins_before, bins)], 4)
        if some:
            whole = [a + b for a, b in zip(whole, bins)]
        before, bins_before = some, bins
    name(lines, whole, 6)
    return sorted(found)


def _best_path(lines: list[int], offsets: list[int], hit: list[list[int]], share: float,
               chance: float) -> tuple[float, list]:
    """The likeliest difference for each line (Viterbi): lines that meet one of the video's speak for it, others against
    it, and the film never runs backwards. None for lines on the way from one difference to the next that fit neither."""
    good, bad = math.log(share / chance), math.log((1 - share) / (1 - chance))
    m, never = len(offsets), float("-inf")
    close = [[j for j in range(m) if j != k and abs(offsets[j] - offsets[k]) <= DRIFT_MS] for k in range(m)]
    score = [never] * m
    left = [(never, 0)] * m
    back = []
    for i, c in enumerate(lines):
        if i:
            for k in range(m):
                if score[k] - LEAVE > left[k][0]:
                    left[k] = (score[k] - LEAVE, i - 1)
        top = sorted(range(m), key=score.__getitem__, reverse=True)[:8] if i else []
        away = sorted((k for k in range(m) if left[k][0] > never), key=lambda k: left[k][0], reverse=True)
        now, came = [], []
        for k in range(m):
            best, prev = 0.0, None
            if score[k] > best:
                best, prev = score[k], (i - 1, k)
            for j in close[k]:
                if score[j] - DRIFT > best:
                    best, prev = score[j] - DRIFT, (i - 1, j)
            for j in top:
                if score[j] - JUMP <= best:
                    break
                if c + offsets[k] >= lines[i - 1] + offsets[j]:
                    best, prev = score[j] - JUMP, (i - 1, j)
                    break
            if left[k][0] > best:
                best, prev = left[k][0], (left[k][1], k)
            for j in away:
                s, at = left[j]
                if s - JUMP <= best:
                    break
                if c + offsets[k] >= lines[at] + offsets[j]:
                    best, prev = s - JUMP, (at, j)
                    break
            now.append(best + (good if hit[k][i] else bad))
            came.append(prev)
        back.append(came)
        score = now
        k = max(range(m), key=score.__getitem__)
        if i == 0 or score[k] > top_score:
            top_score, top_at = score[k], (i, k)
    path, at = [None] * len(lines), top_at
    while at is not None:
        path[at[0]] = at[1]
        at = back[at[0]][at[1]]
    return top_score, path


def _pieces(file_ms: list[int], video: list[int], path: list, rate: float) -> list[dict]:
    """The path as stretches of the file, with the difference measured again every few minutes."""
    n = len(file_ms)
    runs = []  # [first line, last line] with one difference, or one that drifts
    for i in range(n):
        if path[i] is None:
            continue
        if runs and abs(path[i] - path[runs[-1][1]]) <= DRIFT_MS:
            runs[-1][1] = i
        else:
            runs.append([i, i])
    pieces = []
    for r, (a, b) in enumerate(runs):
        rest = []
        for i in range(a, b + 1):
            if path[i] is None:
                continue
            want = file_ms[i] * rate + path[i]
            k = bisect.bisect_left(video, want)
            v = min(video[max(0, k - 1):k + 1], key=lambda v: abs(v - want))
            if abs(v - want) <= WINDOW_MS + 100:
                rest.append((file_ms[i], v - file_ms[i] * rate))
        points, i = [], 0
        while i < len(rest):
            some = [x for x in rest[i:] if x[0] < rest[i][0] + SMOOTH_MS]
            if points and len(some) < 5:
                break
            t = round(sum(x[0] for x in some) / len(some))
            points.append([t, median(x[1] for x in some)])
            i += len(some)
        if not points:
            continue
        # A time between two lines goes with the stretch both are in. At a jump it could belong to either: to neither.
        start = max(file_ms[a] - EDGE_MS, 0 if not a else file_ms[a - 1] + 1 if path[a - 1] is None else file_ms[a])
        stop = min(file_ms[b] + EDGE_MS,
                   ALWAYS if b + 1 == n else file_ms[b + 1] - 1 if path[b + 1] is None else file_ms[b])
        # Where the video has no lines of its own to compare with, nothing speaks against the rest of the file
        if r == 0 and (a == 0 or file_ms[a - 1] * rate + points[0][1] < video[0] - WINDOW_MS):
            start = 0
        if r == len(runs) - 1 and (b + 1 == n or file_ms[b + 1] * rate + points[-1][1] > video[-1] + WINDOW_MS):
            stop = ALWAYS
        flat = lambda t, d: [t, round(t * (rate - 1) + d)]
        ends = [flat(file_ms[a], points[0][1])] if file_ms[a] < points[0][0] else []
        tail = [flat(file_ms[b], points[-1][1])] if file_ms[b] > points[-1][0] else []
        pieces.append({"from": start, "to": stop, "points": ends + [flat(*p) for p in points] + tail})
    return pieces


def moved_by(fit: dict, t: float) -> float | None:
    """What to add to a time in the file. None: the video doesn't have that moment."""
    for p in fit["pieces"]:
        if p["from"] <= t <= p["to"]:
            pts = p["points"]
            if len(pts) == 1:
                return pts[0][1]
            k = next((k for k in range(1, len(pts) - 1) if t <= pts[k][0]), len(pts) - 1)
            (t0, d0), (t1, d1) = pts[k - 1], pts[k]
            if t < pts[0][0] or t > pts[-1][0]:  # past the ends: at the film's speed
                t0, d0 = pts[0] if t < pts[0][0] else pts[-1]
                return d0 + (fit["rate"] - 1) * (t - t0)
            return d0 + (d1 - d0) * (t - t0) / (t1 - t0)
    return None


def valid(fit) -> bool:
    """Could fit_times have said this? None is an answer too: checked, and no match."""
    if fit is None:
        return True
    if not isinstance(fit, dict) or type(fit.get("rate")) not in (int, float) or not 0.9 < fit["rate"] < 1.1:
        return False
    whole = lambda t: type(t) is int and abs(t) < 2 ** 53  # noqa: E731
    pieces, last = fit.get("pieces"), -1
    if not isinstance(pieces, list) or not pieces:
        return False
    for p in pieces:
        if not (isinstance(p, dict) and whole(p.get("from")) and whole(p.get("to")) and last < p["from"] <= p["to"]
                and isinstance(p.get("points"), list) and p["points"]):
            return False
        last, before = p["to"], -1
        for point in p["points"]:
            if not (isinstance(point, list) and len(point) == 2 and all(map(whole, point)) and before < point[0]):
                return False
            before = point[0]
    return True


def contradicts(file_ms: list[int], video_ms: list[int], length_ms: int | None = None) -> bool:
    """With no match: do the video's own subtitles really speak against the file? Not when either has too few lines, or
    the video's are only some of the film's (signs, the foreign parts, a track that stops early). `length_ms`: how long
    the video runs; a whole film's file beside one episode is judged by its lines up to there."""
    if length_ms:
        file_ms = [t for t in file_ms if t <= length_ms]
    if len(file_ms) < FEWEST or len(video_ms) < max(FEWEST, len(file_ms) / 2):
        return False
    return (max(video_ms) - min(video_ms)) * 2 >= max(file_ms) - min(file_ms)
