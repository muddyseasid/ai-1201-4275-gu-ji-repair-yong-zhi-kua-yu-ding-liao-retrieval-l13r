from collections import defaultdict
from .contracts import outlet


def rank_candidates(frame, settings):
    """按发布门槛过滤、分组并排序，返回每个候选的结果包，不写整单结论。

    排序仍反映补纸与原纸的匹配程度：替代路径越短、克重余量越大、证据分越高越靠前，
    同分按记录号兜底。分组容量与最低证据分沿用现行发布设置。
    """
    by_group = defaultdict(list)
    for ref, model in tuple(frame.eligible_sheets.items()):
        if model.score < settings.min_score:
            frame.reject(ref, 'below_evidence_floor')
            continue
        evidence = result_record(model, frame)
        if validate_proof(evidence, frame):
            by_group[model.group].append((model, evidence))
        else:
            frame.reject(ref, 'publication_evidence_missing')
    candidates = []
    for group, packets in by_group.items():
        packets.sort(key=lambda pair: operational_priority(pair[0], frame))
        extras = packets[settings.group_cap:]
        for model, _ in extras:
            frame.reject(model.ref, 'publication_group_limit')
        candidates.extend(packets[:settings.group_cap])
    primary = settings.fields.get('mandatory_group')
    candidates.sort(key=lambda pair: (primary is not None and pair[0].group != primary,
                                      operational_priority(pair[0], frame)))
    return candidates[: frame.demand.limit]


def select_representatives(frame, versions):
    settings = outlet(frame, versions)
    candidates = rank_candidates(frame, settings)
    delivered = [packet for _, packet in candidates]
    if len(delivered) < settings.fields.get('minimum_choices', 0) or (
        settings.fields.get('mandatory_group')
        and not any(x['group'] == settings.fields['mandatory_group'] for x in delivered)
    ):
        frame.rejected_sheets['coverage_below_publication_minimum'] += 1
    return finalize(frame, settings, delivered)


def operational_priority(option, frame):
    return (len(option.material_specs.get('transfer_path', ())), -option.material_specs.get('operating_slack', 0),
            -option.score, option.ref)


def finalize(frame, proof, delivered):
    frame.order_lines = delivered
    frame.supplier_trace['decision'] = 'order-stock_ready' if delivered else 'order-stock_no_action'
    frame.supplier_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('transfer_path', 'operating_slack', 'eligibility', 'edition_stamp', 'grain', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['supplier_line'] = {'sheet_code': entry.ref, 'fiber': entry.material_specs.get('pulp_code'),
                               'grain': entry.material_specs.get('grain'),
                               'source_edges': entry.material_specs.get('transfer_path', [])}
    return record


KNOWN_CRITERIA = ('min_stock_sheets', 'preferred_square', 'max_paper_delay', 'min_fiber_strength', 'max_secondary_pulp', 'max_source_distance', 'required_patch_reach', 'wanted_caliper', 'minimum_wet_strength', 'target_absorb_time', 'max_wood_ash', 'desired_grain_angle', 'min_long_fiber', 'max_sheet_fold', 'max_edge_distortion', 'max_source_age', 'max_lot_variance', 'minimum_run_yield', 'drying_target')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.inventory_profiles)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.material_specs]
    for field in requested:
        values = [item['criteria'][field] for item in frame.order_lines if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.supplier_trace['evidence'] = status


def validate_proof(packet, frame):
    sheet = packet['supplier_line']
    line = sheet['fiber']
    if line:
        if len(sheet['source_edges']) != len(set(sheet['source_edges'])):
            return False
        packet['purchase_request'] = {'catalogue_fiber': line, 'grain': sheet['grain'],
                                      'cross_match': bool(sheet['source_edges']), 'material': sheet['sheet_code']}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.order_lines:
        return
    proof = [value['purchase_request'] for value in frame.order_lines if 'purchase_request' in value]
    origin = {name: frame.inventory_profiles[name] for name in ('bilingual_pulp', 'sheet_stock', 'sheet_ancestry', 'conservation_order') if name in frame.inventory_profiles}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.supplier_trace['conservation_order_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
