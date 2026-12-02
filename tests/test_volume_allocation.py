import itertools
import json
import random
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase

from repairpaper.conservation_order.allocation import allocate_volume
from repairpaper.desk import PaperDesk
from repairpaper.schema import ContractError, PaperInquiry

ROOT = Path(__file__).resolve().parents[1]
DATA = json.loads((ROOT / 'sample_data' / 'repair_sheet_supply.json').read_text(encoding='utf-8'))
CLOCK = DATA['demand']['at']
SHARED_FACTS = {
    'original_fiber': 'kozo-old',
    'grain_requested': 'long',
    'required_gsm': 20,
    'intake_at': CLOCK,
    'min_fiber_strength': 18.0,
    'minimum_wet_strength': 10.0,
}


def volume_request(damages, at=CLOCK):
    return {
        'query': DATA['demand']['query'], 'at': at, 'actor': 'operator', 'scope': 'desk',
        'limit': 20, 'facts': dict(SHARED_FACTS), 'damages': damages,
    }


def packet(ref):
    return {'ref': ref, 'group': 'north', 'criteria': {},
            'supplier_line': {'sheet_code': ref, 'fiber': 'kozo-old', 'grain': ['long'], 'source_edges': []}}


class TestDamageRequestContract(TestCase):
    def test_parses_damages_and_flags_volume_order(self):
        inquiry = PaperInquiry.parse(volume_request([
            {'ref': 'spot-1', 'sheets': 6},
            {'ref': 'spot-2', 'sheets': 3, 'query': '楮紙 kozo', 'facts': {'min_fiber_strength': 20.0}},
        ]))
        self.assertTrue(inquiry.is_volume_order)
        self.assertEqual([d.ref for d in inquiry.damages], ['spot-1', 'spot-2'])
        # 处级事实在整单共享事实上叠加，而非替换。
        strict = inquiry.damages[1]
        self.assertEqual(strict.material_specs['min_fiber_strength'], 20.0)
        self.assertEqual(strict.material_specs['original_fiber'], 'kozo-old')
        self.assertEqual(strict.sheets, 3)
        self.assertEqual(strict.query, '楮紙 kozo')

    def test_plain_request_is_not_a_volume_order(self):
        self.assertFalse(PaperInquiry.parse(DATA['demand']).is_volume_order)

    def test_rejects_duplicate_damage_refs(self):
        with self.assertRaises(ContractError) as seen:
            PaperInquiry.parse(volume_request([{'ref': 'x', 'sheets': 1}, {'ref': 'x', 'sheets': 1}]))
        self.assertEqual(seen.exception.code, 'duplicate_damage_ref')

    def test_rejects_unknown_damage_field_and_bad_sheets(self):
        with self.assertRaises(ContractError) as seen:
            PaperInquiry.parse(volume_request([{'ref': 'x', 'sheets': 1, 'bogus': 1}]))
        self.assertEqual(seen.exception.code, 'unknown_damage_field')
        with self.assertRaises(ContractError) as seen:
            PaperInquiry.parse(volume_request([{'ref': 'x', 'sheets': 0}]))
        self.assertEqual(seen.exception.code, 'invalid_integer')

    def test_rejects_empty_or_oversized_damage_list(self):
        with self.assertRaises(ContractError):
            PaperInquiry.parse(volume_request([]))
        with self.assertRaises(ContractError):
            PaperInquiry.parse(volume_request([{'ref': f's{i}', 'sheets': 1} for i in range(21)]))


class TestAllocationEngine(TestCase):
    def test_keeps_one_first_choice_and_demotes_the_other(self):
        # 同一首选纸批库存只够一处：保一个首选，另一处退到次选。
        spots = [
            ('s1', 6, [('m', packet('A')), ('m', packet('B'))], {'A': 6, 'B': 10}),
            ('s2', 6, [('m', packet('A')), ('m', packet('B'))], {'A': 6, 'B': 10}),
        ]
        result = allocate_volume(spots)
        self.assertEqual(result.status, 'ready')
        self.assertEqual(sorted(o.rank for o in result.assignment.values()), [1, 2])
        self.assertEqual(result.used['A'], 6)
        self.assertEqual(result.used['B'], 6)

    def test_total_sheets_never_break_a_lot_cap(self):
        spots = [
            (f's{i}', 4, [('m', packet('A')), ('m', packet('B')), ('m', packet('C'))],
             {'A': 4, 'B': 4, 'C': 4})
            for i in range(3)
        ]
        result = allocate_volume(spots)
        self.assertEqual(result.status, 'ready')
        self.assertEqual(sorted(o.rank for o in result.assignment.values()), [1, 2, 3])
        self.assertEqual(result.used, {'A': 4, 'B': 4, 'C': 4})
        self.assertTrue(all(result.used[ref] <= result.caps[ref] for ref in result.used))

    def test_spot_without_admissible_candidate_holds_the_whole_order(self):
        result = allocate_volume([('x', 5, [('m', packet('A'))], {'A': 2})])
        self.assertEqual(result.status, 'held')
        self.assertEqual(result.lines, [])
        self.assertEqual(result.shortages[0]['code'], 'insufficient_shared_stock')

    def test_no_candidate_at_all_is_reported(self):
        result = allocate_volume([('x', 1, [], {})])
        self.assertEqual(result.status, 'held')
        self.assertEqual(result.shortages[0]['code'], 'no_admissible_candidate')

    def test_matches_brute_force_across_random_instances(self):
        # 与穷举对比：最优名次向量、可行性与库存上限在随机小算例上完全一致。
        random.seed(42)

        def brute(spec, caps):
            best = None
            for combo in itertools.product(*[range(len(s[2])) for s in spec]):
                used, assign = {}, {}
                for (sref, sheets, opts), idx in zip(spec, combo):
                    ref = opts[idx]
                    if caps[ref] < sheets:
                        break
                    used[ref] = used.get(ref, 0) + sheets
                    assign[sref] = (ref, idx + 1)
                else:
                    if any(used[r] > caps[r] for r in used):
                        continue
                    vec = tuple(sorted(rank for _, rank in assign.values()))
                    if best is None or vec < best[0]:
                        best = (vec,)
            return best

        for _ in range(300):
            n = random.randint(1, 4)
            lot_ids = [chr(65 + i) for i in range(random.randint(1, 4))]
            caps = {lot: random.choice([1, 2, 3, 4, 6, 8, 10]) for lot in lot_ids}
            spec, spots = [], []
            for si in range(n):
                opts = random.sample(lot_ids, random.randint(1, len(lot_ids)))
                random.shuffle(opts)
                sheets = random.randint(1, 5)
                spec.append((f's{si}', sheets, opts))
                spots.append((f's{si}', sheets, [('m', packet(o)) for o in opts], caps))
            result = allocate_volume(spots)
            optimum = brute(spec, caps)
            if optimum is None:
                self.assertEqual(result.status, 'held')
                continue
            self.assertEqual(result.status, 'ready')
            self.assertEqual(tuple(sorted(o.rank for o in result.assignment.values())), optimum[0])
            self.assertTrue(all(result.used[ref] <= result.caps[ref] for ref in result.used))


class TestWholeVolumeDesk(TestCase):
    def setUp(self):
        self.dir = TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.db = Path(self.dir.name) / 'volume.sqlite'
        self.desk = PaperDesk(self.db)
        self.desk.publish(DATA['seed'])

    def lookup(self, damages):
        return self.desk.lookup(volume_request(damages))

    def test_single_damage_order_matches_single_inquiry_pipeline(self):
        answer = self.lookup([{'ref': 'only', 'sheets': 6, 'facts': {'min_stock_sheets': 6.0}}])
        self.assertEqual(answer['context']['decision'], 'order-stock_ready')
        self.assertEqual(answer['volume']['status'], 'ready')
        self.assertEqual(len(answer['result']), 1)
        line = answer['result'][0]
        self.assertEqual(line['damage_ref'], 'only')
        self.assertEqual(line['allocated_sheets'], 6)
        self.assertEqual(line['candidate_rank'], 1)

    def test_shared_cap_pushes_second_spot_to_its_next_candidate(self):
        answer = self.lookup([
            {'ref': 'spot-1', 'sheets': 6, 'facts': {'min_stock_sheets': 6.0}},
            {'ref': 'spot-2', 'sheets': 6, 'facts': {'min_stock_sheets': 6.0}},
        ])
        assigned = {spot['ref']: spot['assigned'] for spot in answer['volume']['damages']}
        self.assertEqual(assigned['spot-1'], 'replacement-a')
        self.assertEqual(assigned['spot-2'], 'replacement-b')
        used = answer['volume']['allocated']
        caps = answer['volume']['stock_caps']
        self.assertTrue(all(used[ref] <= caps[ref] for ref in used))

    def test_per_spot_specs_restrict_its_own_candidates(self):
        answer = self.lookup([
            {'ref': 'lenient', 'sheets': 4},
            {'ref': 'strict', 'sheets': 4, 'facts': {'min_fiber_strength': 20.0}},
        ])
        counts = {spot['ref']: spot['candidate_count'] for spot in answer['volume']['damages']}
        assigned = {spot['ref']: spot['assigned'] for spot in answer['volume']['damages']}
        self.assertEqual(counts['lenient'], 2)
        self.assertEqual(counts['strict'], 1)
        self.assertEqual(assigned['strict'], 'replacement-b')

    def test_any_shortage_holds_and_emits_no_lines(self):
        answer = self.lookup([
            {'ref': 'spot-1', 'sheets': 6}, {'ref': 'spot-2', 'sheets': 7}, {'ref': 'spot-3', 'sheets': 5},
        ])
        self.assertEqual(answer['context']['decision'], 'order-stock_held')
        self.assertEqual(answer['result'], [])
        self.assertEqual(answer['volume']['status'], 'held')
        self.assertTrue(answer['volume']['shortages'])

    def test_restock_then_reissue_signs_against_current_stock(self):
        held = self.lookup([
            {'ref': 'spot-1', 'sheets': 6}, {'ref': 'spot-2', 'sheets': 7}, {'ref': 'spot-3', 'sheets': 5},
        ])
        self.assertEqual(held['volume']['status'], 'held')
        restocked = dict(DATA['seed']['operations']['sheet_stock'][1])
        restocked['stock_sheets'] = 20.0
        self.desk.publish({'command': 'restock-b', 'expected': 1, 'reason': '补足库存',
                           'operations': {'sheet_stock': [restocked]}})
        reissued = self.lookup([
            {'ref': 'spot-1', 'sheets': 6}, {'ref': 'spot-2', 'sheets': 7}, {'ref': 'spot-3', 'sheets': 5},
        ])
        self.assertEqual(reissued['context']['decision'], 'order-stock_ready')
        self.assertEqual(reissued['volume']['status'], 'ready')
        self.assertEqual(len(reissued['result']), 3)
        caps, used = reissued['volume']['stock_caps'], reissued['volume']['allocated']
        self.assertTrue(all(used[ref] <= caps[ref] for ref in used))
