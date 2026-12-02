from collections import Counter
import json

from ..schema import ContractError, encode, key
from .allocation import allocate_volume
from .contracts import ConservationEdition, verify
from .publication import outlet, rank_candidates, select_representatives

STAGE = 'conservation_order'


def apply_patch(previous, changes, revision):
    stored = {row['ref']: row for row in previous}
    failed = []
    refs = Counter(row.get('ref') for row in changes if isinstance(row, dict) and isinstance(row.get('ref'), str))
    for position, change in enumerate(changes, 1):
        try:
            if not isinstance(change, dict):
                raise ContractError('invalid_row', 'expected an object')
            reference = key(change.get('ref'), 'ref')
            if refs[reference] > 1:
                raise ContractError('duplicate_patch_key', reference)
            if change.get('delete') is True:
                if change.keys() != {'ref', 'delete'}:
                    raise ContractError('ambiguous_tombstone', reference)
                if reference not in stored:
                    raise ContractError('missing_tombstone', reference)
                del stored[reference]
                continue
            record = ConservationEdition.parse(change)
            verify(record, stored)
            stored[reference] = json.loads(encode(record.dump()))
        except ContractError as rejected:
            failed.append({'row': position, 'code': rejected.code, 'detail': str(rejected)})
    return [stored[ref] for ref in sorted(stored)], failed


def evaluate(frame, source):
    decoded = [ConservationEdition.parse(row) for row in source]
    if frame.skip_delivery:
        # 子评审只跑完前序各模块的规格筛选；发布门槛排序与交付由整单评审统一裁决一次。
        return
    if frame.demand.is_volume_order:
        evaluate_volume(frame, decoded)
    else:
        select_representatives(frame, decoded)


def evaluate_volume(frame, versions):
    settings = outlet(frame, versions)
    spots = []
    for damage in frame.demand.damages:
        review = frame.damage_reviews.get(damage.ref)
        if review is None:
            continue
        ranked = rank_candidates(review, settings)
        cap_lookup = {ref: int(model.material_specs['stock_sheets'])
                      for ref, model in review.eligible_sheets.items()
                      if model.material_specs.get('stock_sheets') is not None}
        spots.append((damage.ref, damage.sheets, ranked, cap_lookup))

    result = allocate_volume(spots)
    frame.volume_allocation = {
        'status': result.status,
        'caps': result.caps,
        'used': result.used,
        'shortages': result.shortages,
    }

    if result.status != 'ready':
        # 任何一处缺纸都先缓签：不写订料行，待补足库存后按现库存重查签发。
        frame.order_lines = []
        frame.supplier_trace['decision'] = 'order-stock_held'
        frame.supplier_trace['publication'] = settings.ref
        frame.supplier_trace['volume'] = frame.volume_allocation
        for shortage in result.shortages:
            frame.rejected_sheets[shortage['code']] += 1
        return

    frame.order_lines = result.lines
    frame.supplier_trace['decision'] = 'order-stock_ready'
    frame.supplier_trace['publication'] = settings.ref
    frame.supplier_trace['volume'] = frame.volume_allocation
    _volume_receipt(frame, settings, result)


def _volume_receipt(frame, settings, result):
    proof = [line['purchase_request'] | {'damage_ref': line['damage_ref'],
                                         'allocated_sheets': line['allocated_sheets']}
             for line in result.lines if 'purchase_request' in line]
    if not proof:
        return
    from ..schema import checksum
    origin = {name: frame.inventory_profiles[name]
              for name in ('bilingual_pulp', 'sheet_stock', 'sheet_ancestry', 'conservation_order')
              if name in frame.inventory_profiles}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    frame.supplier_trace['conservation_order_receipt'] = {
        'count': len(proof), 'digest': checksum(packet),
        'versions': {key: value['version'] for key, value in origin.items()}}
