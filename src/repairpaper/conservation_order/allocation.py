"""整册多处破损的共享库存分配。

每处破损只能在符合自身规格的候选里挑一个纸批；同一纸批写进订料单的总张数
不得超过在库 ``stock_sheets`` 上限。候选按与原纸的匹配程度排序（沿用发布排序），
分配在满足全部库存上限的前提下让最差的一处也尽量拿到靠前的候选。
"""
from dataclasses import dataclass, field

from ..schema import number


@dataclass(frozen=True, slots=True)
class SpotOption:
    ref: str
    rank: int          # 1-based 候选名次，越小匹配越好
    packet: dict
    cap: int           # 该纸批当前在库张数（共享上限）


@dataclass(slots=True)
class SpotDemand:
    ref: str
    sheets: int
    options: list[SpotOption] = field(default_factory=list)


@dataclass(slots=True)
class AllocationResult:
    status: str                          # ready 或 held
    assignment: dict = field(default_factory=dict)   # spot_ref -> SpotOption
    lines: list[dict] = field(default_factory=list)
    shortages: list[dict] = field(default_factory=list)
    caps: dict = field(default_factory=dict)         # sheet_ref -> 库存上限
    used: dict = field(default_factory=dict)         # sheet_ref -> 已分配张数


def stock_cap(packet):
    measured = packet.get('criteria', {}).get('min_stock_sheets', {}).get('observed')
    if measured is None:
        measured = packet.get('stock_sheets')
    if measured is None:
        return None
    return int(number(measured, 'stock_sheets', 0, 1_000_000))


def build_spots(spots):
    """把每处破损的候选包转成带库存上限的分配选项，记录无法计量库存的候选。

    ``spots`` 每项为 (破损编号, 需纸张数, 候选序列, 库存上限映射)；上限映射来自
    子评审已通过规格校验的在库模型，避免依赖该处是否提出了最低库存条件。
    """
    demands, unmeasured = [], []
    caps = {}
    for spot_ref, sheets, ranked, cap_lookup in spots:
        demand = SpotDemand(spot_ref, sheets)
        for position, (model, packet) in enumerate(ranked, 1):
            cap = cap_lookup.get(packet['ref'])
            if cap is None:
                cap = stock_cap(packet)
            if cap is None:
                unmeasured.append({'damage': spot_ref, 'sheet': packet['ref'],
                                   'code': 'stock_cap_unknown'})
                continue
            caps[packet['ref']] = cap
            demand.options.append(SpotOption(packet['ref'], position, packet, cap))
        demands.append(demand)
    return demands, caps, unmeasured


def greedy_seed(demands, caps):
    """先按各处首选贪心落位，给回溯一个较好的上界。"""
    remaining = dict(caps)
    chosen = {}
    for demand in sorted(demands, key=lambda d: (len(d.options), d.ref)):
        pick = None
        for option in demand.options:
            if remaining.get(option.ref, 0) >= demand.sheets:
                pick = option
                break
        if pick is None:
            return None
        chosen[demand.ref] = pick
        remaining[pick.ref] = remaining.get(pick.ref, 0) - demand.sheets
    return chosen


def search(demands, caps, node_budget=200_000):
    """MRV + 容许下界剪枝的回溯，按名次向量字典序求最优可行分配。

    名次向量按升序排列后字典序比较，等价于先让拿到最差候选的那处尽量靠前，再逐次
    改善其余各处。剪枝用「当前部分名次 + 每个未决处此刻能取到的最靠前名次」作为乐观
    下界：随着库存被占用，未决处的可行名次只会更差，所以该下界不会高估任何真实补全，
    据此剪枝不会漏掉更优解。
    """
    incumbent = greedy_seed(demands, caps)
    best = incumbent
    best_vector = tuple(sorted(best[d.ref].rank for d in demands)) if best is not None else None
    remaining = dict(caps)
    work = {}
    nodes = 0

    def optimistic(vector, pending):
        lower = list(vector)
        for demand in pending:
            feasible = (o.rank for o in demand.options if remaining.get(o.ref, 0) >= demand.sheets)
            lower.append(min(feasible, default=10**9))
        return tuple(sorted(lower))

    def backtrack(pending, vector):
        nonlocal best, best_vector, nodes
        nodes += 1
        if nodes > node_budget:
            return
        if not pending:
            ordered = tuple(sorted(vector))
            if best_vector is None or ordered < best_vector:
                best_vector, best = ordered, dict(work)
            return
        if best_vector is not None and optimistic(vector, pending) >= best_vector:
            return  # 乐观补全都不优于现任解，此分支无更优可行分配。
        # 最小剩余候选（MRV）优先，尽早暴露必然缺纸的破损处。
        position = min(range(len(pending)),
                       key=lambda i: (sum(1 for o in pending[i].options
                                          if remaining.get(o.ref, 0) >= pending[i].sheets),
                                      pending[i].ref))
        demand = pending.pop(position)
        feasible = [o for o in demand.options if remaining.get(o.ref, 0) >= demand.sheets]
        for option in feasible:
            remaining[option.ref] -= demand.sheets
            work[demand.ref] = option
            backtrack(pending, vector + (option.rank,))
            remaining[option.ref] += demand.sheets
        work.pop(demand.ref, None)
        pending.insert(position, demand)

    backtrack(list(demands), ())
    return best


def allocate_volume(spots):
    demands, caps, unmeasured = build_spots(spots)
    shortages = list(unmeasured)
    empty = [d.ref for d in demands if not d.options]
    if empty:
        for ref in empty:
            shortages.append({'damage': ref, 'code': 'no_admissible_candidate'})
        return AllocationResult('held', shortages=shortages, caps=caps)

    assignment = search(demands, caps)
    if assignment is None:
        for demand in demands:
            shortages.append({'damage': demand.ref, 'needed_sheets': demand.sheets,
                              'code': 'insufficient_shared_stock'})
        return AllocationResult('held', shortages=shortages, caps=caps)

    used = {}
    for demand in demands:
        option = assignment[demand.ref]
        used[option.ref] = used.get(option.ref, 0) + demand.sheets

    result = AllocationResult('ready', assignment=assignment, caps=caps, used=used)
    for demand in demands:
        option = assignment[demand.ref]
        line = dict(option.packet)
        line['damage_ref'] = demand.ref
        line['allocated_sheets'] = demand.sheets
        line['candidate_rank'] = option.rank
        line['stock_cap'] = option.cap
        result.lines.append(line)
    return result
