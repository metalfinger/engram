"""bench_local.py — compare embedding models on the real brain WITHOUT touching Qdrant.

bench_embeddings.py indexes each candidate into a scratch Qdrant Cloud collection. This
one keeps everything on the machine: same chunking, same per-model prompts, same probes,
but the vectors live in a numpy file and search is a matrix product. Use it to decide
whether a candidate is worth a real re-embed before spending one.

--report also tests a link lift (does a candidate linked to other strong candidates
deserve a boost?). --rerank tries rerankers on the fused top 8.

Results on 2026-12-21 (50 probes, 10,208 chunks; columns R@1 / R@3 / MRR):
    text only                         0.560 0.620 0.612
    EmbeddingGemma 300m, fused        0.760 0.940 0.851   <- live
    EmbeddingGemma 2, fused           0.700 0.880 0.801   worse: do not switch
    link lift, best setting, holdout  0.600 0.960 0.777   vs 0.680 without: do not build
    + MiniLM-L-6 rerank, blended      0.820 0.940 0.884   (0.840 on the matched chunk)
    + small ColBERT rerank            0.780-0.800 R@1     no better than MiniLM
The brain's research note has the reasoning: projects/personal/engram/research/.

Read-only on the brain. Run it from a scratch venv with onnxruntime-gpu if there is a
GPU (CPU manages ~0.4 chunks/s); never install that into the server's venv. Do not run
it beside the test suite: together they exhausted this machine's memory.

Usage (from server/):
    python scripts/bench_local.py --brain <dir> --out <dir> --embed <tag> [--batch 4]
    python scripts/bench_local.py --brain <dir> --out <dir> --report
    python scripts/bench_local.py --brain <dir> --out <dir> --rerank [--colbert-only]
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from bench_embeddings import PROBES  # noqa: E402
from bench_fusion import CAND, LIMIT, fuse, metrics, rank_of  # noqa: E402

from engram_server import semantic  # noqa: E402
from engram_server.config import Settings  # noqa: E402
from engram_server.errors import KBError  # noqa: E402
from engram_server.search import query_variants, search as run_text  # noqa: E402

GEMMA = semantic._PROFILES[semantic.EMBEDDINGGEMMA]
# tag -> (repo, profile). Gemma 2's card gives the same prompt strings as Gemma 1.
MODELS = {
    "gemma1": (semantic.EMBEDDINGGEMMA, GEMMA),
    "gemma2": ("onnx-community/embeddinggemma-2-ONNX", GEMMA),
}


class _WithEmptyModalities:
    """EmbeddingGemma 2's text graph also declares image/video/audio feature inputs.
    Text-only use feeds each one zero rows; this wraps the session so the production
    embedder class can drive it unchanged."""

    def __init__(self, session) -> None:
        self._session = session
        self._extra = {
            i.name: np.zeros([d if isinstance(d, int) else 0 for d in i.shape], dtype=np.float32)
            for i in session.get_inputs() if i.name not in ("input_ids", "attention_mask")
        }

    def run(self, outputs, feed):
        return self._session.run(outputs, {**feed, **self._extra})


def corpus(brain: Path) -> list[tuple[str, semantic.Chunk]]:
    index = semantic.SemanticIndex(Settings(brain_path=brain))
    out = []
    for f in sorted(brain.rglob("*.md")):
        rel = f.relative_to(brain).as_posix()
        if ".git" in f.parts or f.name in semantic._SKIP_NAMES:
            continue
        if rel.split("/", 1)[0] in semantic._EPHEMERAL_ROOTS:
            continue
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        out += [(rel, c) for c in index.chunk_file(rel, text)]
    return out


def embed(tag: str, brain: Path, out: Path, batch: int = 16) -> None:
    repo, profile = MODELS[tag]
    # Real files in a plain folder: onnxruntime refuses external weights that resolve
    # outside the model's directory, which is what the HF cache's links do for a
    # freshly downloaded repo ("External data path escapes model directory").
    import huggingface_hub
    import onnxruntime as ort

    # CPU does ~0.4 chunks/s on this corpus. With onnxruntime-gpu installed (a scratch
    # venv, never the server's) the same pass takes minutes; without it, this is a no-op.
    if "CUDAExecutionProvider" in ort.get_available_providers():
        ort.preload_dlls()
        make = ort.InferenceSession
        ort.InferenceSession = lambda path, providers=None, **kw: make(
            path, providers=["CUDAExecutionProvider", "CPUExecutionProvider"], **kw)

    fetch = huggingface_hub.hf_hub_download
    huggingface_hub.hf_hub_download = lambda r, f: fetch(r, f, local_dir=out / "models" / tag)
    try:
        model = semantic._OnnxSentenceEmbedder(repo, batch_size=batch)
    finally:
        huggingface_hub.hf_hub_download = fetch
    model._session = _WithEmptyModalities(model._session)
    chunks = corpus(brain)
    docs = [profile.doc_prompt.format(title=c.heading or "none", text=c.text) for _p, c in chunks]
    t = time.perf_counter()
    # Shortest first, so a batch is padded to its own longest text and not the corpus's.
    order = sorted(range(len(docs)), key=lambda i: len(docs[i]))
    vecs: list = [None] * len(docs)
    for n, v in enumerate(model.embed([docs[i] for i in order])):
        vecs[order[n]] = v
        if n % 1000 == 0:
            print(f"[{tag}] {n}/{len(docs)} {time.perf_counter() - t:.0f}s", flush=True)
    index_s = time.perf_counter() - t
    queries, q_ms = [], []
    for q, _n in PROBES:
        variants = query_variants(q)
        t = time.perf_counter()
        queries.append(list(model.embed([profile.query_prompt.format(text=v) for v in variants])))
        q_ms.append((time.perf_counter() - t) * 1000 / len(variants))
    np.savez(out / f"{tag}.npz", docs=np.array(vecs, dtype=np.float32),
             queries=np.array([v for qs in queries for v in qs], dtype=np.float32))
    (out / f"{tag}.json").write_text(json.dumps({
        "paths": [p for p, _c in chunks], "variants": [len(qs) for qs in queries],
        "index_s": index_s, "q_ms": sorted(q_ms)[len(q_ms) // 2], "chunks": len(chunks),
    }))
    print(f"[{tag}] done: {len(chunks)} chunks in {index_s:.0f}s")


def _norm(m: np.ndarray) -> np.ndarray:
    return m / np.clip(np.linalg.norm(m, axis=1, keepdims=True), 1e-12, None)


def sem_lists(tag: str, out: Path) -> list[list[list[tuple[str, float]]]]:
    """Per probe, per query variant: best chunk per path, as SemanticIndex.search does."""
    meta = json.loads((out / f"{tag}.json").read_text())
    data = np.load(out / f"{tag}.npz")
    docs, queries, paths = _norm(data["docs"]), _norm(data["queries"]), meta["paths"]
    result, at = [], 0
    for n in meta["variants"]:
        per_variant = []
        for q in queries[at:at + n]:
            scores = docs @ q
            best: dict[str, float] = {}
            for i in np.argsort(-scores)[: CAND * 4]:
                best.setdefault(paths[i], float(scores[i]))
            per_variant.append(sorted(best.items(), key=lambda kv: -kv[1])[:CAND])
        result.append(per_variant)
        at += n
    return result


def report(brain: Path, out: Path) -> None:
    all_paths = [p.relative_to(brain).as_posix() for p in brain.rglob("*.md")]
    live = [i for i, (_q, n) in enumerate(PROBES) if any(n in p for p in all_paths)]
    print(f"probes with a target still in the brain: {len(live)}/{len(PROBES)}")
    text = []
    for q, _n in PROBES:
        lists = []
        for i, v in enumerate(query_variants(q)):
            try:
                lists.append([(r["path"], r["score"]) for r in run_text(brain, v, limit=CAND)])
            except KBError:
                lists.append(None if i else [])
        text.append(lists)
    print("columns: R@1 R@3 MRR")
    fmt = lambda m: f"{m[0]:.3f} {m[1]:.3f} {m[2]:.3f}"  # noqa: E731
    text_only = metrics([rank_of(fuse(text[i], [None], 1, 60, False), PROBES[i][1]) for i in live])
    print(f"{'text only':28s} {fmt(text_only)}")
    ranks_by_tag = {}
    for tag in MODELS:
        if not (out / f"{tag}.json").exists():
            continue
        meta = json.loads((out / f"{tag}.json").read_text())
        sem = sem_lists(tag, out)
        vec = [rank_of([p for p, _s in sem[i][0]][:LIMIT], PROBES[i][1]) for i in live]
        print(f"{tag + ' vector only':28s} {fmt(metrics(vec))}   "
              f"({meta['chunks']} chunks, index {meta['index_s']:.0f}s, query {meta['q_ms']:.0f} ms)")
        for expand in (False, True):
            ranks = [rank_of(fuse(text[i], sem[i], GEMMA.fusion_weight, 60, expand), PROBES[i][1]) for i in live]
            print(f"{tag + (' fused, expand' if expand else ' fused'):28s} {fmt(metrics(ranks))}")
            ranks_by_tag[(tag, expand)] = ranks
    if ("gemma1", False) in ranks_by_tag and ("gemma2", False) in ranks_by_tag:
        a, b = ranks_by_tag[("gemma1", False)], ranks_by_tag[("gemma2", False)]
        worse = lambda x, y: (x or 99) > (y or 99)  # noqa: E731
        print(f"\nfused, per probe: gemma2 better on {sum(worse(x, y) for x, y in zip(a, b))}, "
              f"worse on {sum(worse(y, x) for x, y in zip(a, b))}, same on {sum(x == y for x, y in zip(a, b))}")


def link_graph(brain: Path) -> dict[str, set[str]]:
    """Undirected concept graph from the markdown links in each body."""
    import posixpath
    import re

    link = re.compile(r"\]\(([^)#\s]+\.md)(?:#[^)]*)?\)")
    graph: dict[str, set[str]] = {}
    for f in brain.rglob("*.md"):
        if ".git" in f.parts:
            continue
        rel = f.relative_to(brain).as_posix()
        try:
            text = f.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for target in link.findall(text):
            if "://" in target:
                continue
            dst = posixpath.normpath(posixpath.join(posixpath.dirname(rel), target))
            if dst != rel and not dst.startswith(".."):
                graph.setdefault(rel, set()).add(dst)
                graph.setdefault(dst, set()).add(rel)
    return graph


def fused_scores(text_lists, sem, w: float, k: int = 60) -> dict[str, float]:
    """bench_fusion.fuse (raw-query vector list), but keeping every candidate's score."""
    from bench_fusion import _as_rows
    from engram_server.search import union_max

    scores: dict[str, float] = {}
    lists = [(1.0, union_max([_as_rows(lst) for lst in text_lists if lst]))]
    lists.append((w, _as_rows(sem[0])))
    for weight, ranked in lists:
        for rank, r in enumerate(ranked):
            scores[r["path"]] = scores.get(r["path"], 0.0) + weight / (k + rank + 1)
    return scores


def link_report(brain: Path, out: Path, tag: str) -> None:
    """Does a candidate that is LINKED to other strong candidates deserve a lift?
    lam is chosen on the tune half only; the holdout half is what counts."""
    from bench_fusion import split

    graph = link_graph(brain)
    all_paths = {p.relative_to(brain).as_posix() for p in brain.rglob("*.md")}
    text = []
    for q, _n in PROBES:
        lists = []
        for v in query_variants(q):
            try:
                lists.append([(r["path"], r["score"]) for r in run_text(brain, v, limit=CAND)])
            except KBError:
                lists.append(None)
        text.append(lists)
    sem = sem_lists(tag, out)

    def ranks(idx, lam: float, top: int):
        got = []
        for i in idx:
            base = fused_scores(text[i], sem[i], GEMMA.fusion_weight)
            strong = sorted(base, key=base.get, reverse=True)[:top]
            boosted = {p: s + lam * sum(base[q] for q in strong if q != p and q in graph.get(p, ()))
                       for p, s in base.items()}
            order = sorted(boosted, key=boosted.get, reverse=True)[:LIMIT]
            got.append(rank_of(order, PROBES[i][1]))
        return metrics(got)

    tune, hold = split()
    live = lambda idx: [i for i in idx if any(PROBES[i][1] in p for p in all_paths)]  # noqa: E731
    tune, hold = live(tune), live(hold)
    fmt = lambda m: f"{m[0]:.3f} {m[1]:.3f} {m[2]:.3f}"  # noqa: E731
    grid = [(lam, top) for lam in (0.1, 0.25, 0.5, 1.0) for top in (3, 5, 8)]
    best = max(grid, key=lambda g: (ranks(tune, *g)[2], ranks(tune, *g)[0]))
    print(f"\nlink lift on {tag} ({sum(len(v) for v in graph.values()) // 2} links)  columns: R@1 R@3 MRR")
    print(f"  tune    ({len(tune)}): none {fmt(ranks(tune, 0, 5))}   best lam={best[0]} top={best[1]} {fmt(ranks(tune, *best))}")
    print(f"  holdout ({len(hold)}): none {fmt(ranks(hold, 0, 5))}   same setting           {fmt(ranks(hold, *best))}")


def rerank_report(brain: Path, out: Path, tag: str = "gemma1", only_colbert: bool = False) -> None:
    """Rerank the fused top 8 and see whether the right concept moves to first.
    Two document texts: what production reranks today (title + description) and the
    chunk that matched. Two orderings: the reranker's own, and production's blend
    (0.7 * fused + 0.3 * reranker)."""
    from fastembed import LateInteractionTextEmbedding
    from fastembed.rerank.cross_encoder import TextCrossEncoder

    meta = json.loads((out / f"{tag}.json").read_text())
    data = np.load(out / f"{tag}.npz")
    docs, queries = _norm(data["docs"]), _norm(data["queries"])
    chunk_paths = meta["paths"]
    chunks = corpus(brain)
    assert [p for p, _c in chunks] == chunk_paths, "brain changed since the embed pass; re-run --embed"
    sem = sem_lists(tag, out)

    cases = []  # (query, needle, [(path, fused, head_text, chunk_text)])
    at = 0
    for i, (q, needle) in enumerate(PROBES):
        lists = []
        for v in query_variants(q):
            try:
                lists.append([(r["path"], r["score"]) for r in run_text(brain, v, limit=CAND)])
            except KBError:
                lists.append(None)
        base = fused_scores(lists, sem[i], GEMMA.fusion_weight)
        top = sorted(base, key=base.get, reverse=True)[:LIMIT]
        scores = docs @ queries[at]
        at += meta["variants"][i]
        rows = []
        for path in top:
            own = [j for j, p in enumerate(chunk_paths) if p == path]
            best = max(own, key=lambda j: scores[j]) if own else None
            head = chunks[own[0]][1].text[:300] if own else path
            rows.append((path, base[path], head, chunks[best][1].text[:1500] if best is not None else path))
        cases.append((q, needle, rows))

    fmt = lambda m: f"{m[0]:.3f} {m[1]:.3f} {m[2]:.3f}"  # noqa: E731
    none = metrics([rank_of([r[0] for r in rows], n) for _q, n, rows in cases])
    print(f"\nrerank of the fused top {LIMIT} ({tag})   columns: R@1 R@3 MRR")
    print(f"  {'no rerank':52s} {fmt(none)}")

    def run(name: str, score_fn) -> None:
        for field, label in ((2, "intro"), (3, "matched chunk")):
            pure, blend, ms = [], [], []
            for q, needle, rows in cases:
                t = time.perf_counter()
                s = score_fn(q, [r[field] for r in rows])
                ms.append((time.perf_counter() - t) * 1000)
                order = [rows[j][0] for j in np.argsort(-np.array(s))]
                pure.append(rank_of(order, needle))
                fmax = max(r[1] for r in rows) or 1.0
                lo, hi = min(s), max(s)
                b = [0.7 * rows[j][1] / fmax + 0.3 * ((s[j] - lo) / (hi - lo) if hi > lo else 0.0)
                     for j in range(len(rows))]
                blend.append(rank_of([rows[j][0] for j in np.argsort(-np.array(b))], needle))
            med = sorted(ms)[len(ms) // 2]
            print(f"  {name + ', ' + label + ', own order':52s} {fmt(metrics(pure))}   {med:.0f} ms")
            print(f"  {name + ', ' + label + ', blended':52s} {fmt(metrics(blend))}")

    # bge-reranker-v2-m3 is left out on purpose: ~2 GB, and the server shares its machine.
    cross = () if only_colbert else ("Xenova/ms-marco-MiniLM-L-6-v2", "jinaai/jina-reranker-v1-turbo-en")
    for model in cross:
        try:
            ce = TextCrossEncoder(model_name=model)
            run(model.split("/")[1], lambda q, texts, ce=ce: [float(x) for x in ce.rerank(q, texts)])
        except Exception as exc:  # noqa: BLE001
            print(f"  {model}: skipped ({type(exc).__name__}: {str(exc)[:80]})")
    for model in ("mixedbread-ai/mxbai-edge-colbert-v0-17m", "answerdotai/answerai-colbert-small-v1"):
        try:
            li = LateInteractionTextEmbedding(model_name=model)

            def maxsim(q, texts, li=li):
                qv = next(iter(li.query_embed(q)))
                return [float((qv @ d.T).max(axis=1).sum()) for d in li.embed(texts)]

            run(model.split("/")[1], maxsim)
        except Exception as exc:  # noqa: BLE001
            print(f"  {model}: skipped ({type(exc).__name__}: {str(exc)[:80]})")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--brain", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--embed", choices=sorted(MODELS))
    ap.add_argument("--batch", type=int, default=16, help="smaller when the GPU is shared")
    ap.add_argument("--report", action="store_true")
    ap.add_argument("--rerank", action="store_true")
    ap.add_argument("--colbert-only", action="store_true")
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    if args.embed:
        embed(args.embed, args.brain, args.out, args.batch)
    if args.report:
        report(args.brain, args.out)
        for tag in MODELS:
            if (args.out / f"{tag}.json").exists():
                link_report(args.brain, args.out, tag)
    if args.rerank:
        rerank_report(args.brain, args.out, only_colbert=args.colbert_only)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
