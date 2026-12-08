"""Exploratory paired UTC-day cluster bootstrap; no promotion authority."""
import math
import random
from collections import defaultdict
from model_registry import utc
from paired_evaluation import compare, score

def quantile(sorted_values, q):
    i = (len(sorted_values)-1)*q
    lo = math.floor(i)
    hi = math.ceil(i)
    return sorted_values[lo] + (i-lo)*(sorted_values[hi]-sorted_values[lo])

def uncertainty(champion, challenger, rows, *, repetitions=5000, seed=42, block_days=1):
    """Resample observed UTC calendar blocks as clusters, preserving paired scores.

    Assumes blocks are approximately independent; gaps and cross-block dependence
    are not modeled. Intervals are descriptive, not promotion evidence.
    """
    if type(repetitions) is not int or not 1000 <= repetitions <= 20000:
        raise ValueError("repetitions must be 1000..20000")
    if type(block_days) is not int or not 1 <= block_days <= 7:
        raise ValueError("block_days must be 1..7")
    rows = list(rows)
    report = compare(champion, challenger, rows)
    groups = defaultdict(lambda: [0, 0., 0., 0.])
    for row in rows:
        key = utc(row["predicted_at"]).date().toordinal() // block_days
        a = score(row["champion_probability"], row["label"])
        b = score(row["challenger_probability"], row["label"])
        group = groups[key]
        group[0] += 1
        for i in range(3):
            group[i+1] += b[i]-a[i]
    blocks = list(groups.values())
    count = len(blocks)
    result = {"paired":report, "block_days":block_days, "observed_blocks":count,
              "block_sizes":[b[0] for b in blocks], "repetitions":repetitions,
              "seed":seed, "intervals":None, "deployment_authorized":False,
              "independent_validation_verified":False}
    if count < 20:
        result["status"] = "insufficient_blocks"
        return result
    rng = random.Random(seed)
    draws = [[],[],[]]
    for _ in range(repetitions):
        sums = [0,0.,0.,0.]
        for _ in range(count):
            b = blocks[rng.randrange(count)]
            for i in range(4):
                sums[i] += b[i]
        for i in range(3):
            draws[i].append(sums[i+1]/sums[0])
    result["intervals"] = {}
    for name, values in zip(("log_loss","brier","accuracy"), draws):
        values.sort()
        result["intervals"][name] = {"difference":"challenger_minus_champion",
            "estimate":report["metrics"]["challenger"][name]-report["metrics"]["champion"][name],
            "lower":quantile(values,.025),"upper":quantile(values,.975)}
    result["status"] = "exploratory_intervals_only"
    return result
