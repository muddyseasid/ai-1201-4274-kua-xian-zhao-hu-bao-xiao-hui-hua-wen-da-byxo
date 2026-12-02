from collections import Counter, defaultdict
from heapq import heappop, heappush
from .contracts import outlet

def select_representatives(frame, versions):
    proof = outlet(frame, versions)
    cap = Counter()
    results = []
    # Relevance decides the quota; a later-effective notice must not jump ahead
    # of a more relevant main clause. The mandatory group only breaks ties, so a
    # short mandatory group is reported later rather than allowed to evict the
    # main clause.
    preferred = proof.fields.get('mandatory_group')
    ready = []
    for candidate in list(frame.citeable_clauses.values()):
        if candidate.score < proof.min_score:
            # Weak clauses are eliminated before any slot is allocated so they
            # cannot occupy quota that a relevant clause still needs.
            frame.reject(candidate.ref, 'below_evidence_floor')
        else:
            ready.append(candidate)
    ready.sort(key=lambda row: operational_priority(row, frame, preferred))
    for candidate in ready:
        if len(results) >= frame.demand.limit:
            break
        if cap[candidate.group] >= proof.group_cap:
            frame.reject(candidate.ref, 'publication_group_limit')
            continue
        proposal = result_record(candidate, frame)
        if not validate_proof(proposal, frame):
            frame.reject(candidate.ref, 'publication_evidence_missing')
            continue
        cap[candidate.group] += 1
        results.append(proposal)
    record_shortfall(frame, proof, results, cap)
    return finalize(frame, proof, results)


def operational_priority(option, frame, preferred=None):
    return (-option.score, -option.claim_facts.get('edition_stamp', 0),
            -len(option.claim_facts.get('citations', ())),
            option.group != preferred if preferred else False, option.ref)


def record_shortfall(frame, proof, delivered, cap):
    preferred = proof.fields.get('mandatory_group')
    minimum = proof.fields.get('minimum_choices', 0)
    missing_groups = {}
    if preferred:
        missing_groups[preferred] = max(0, 1 - cap[preferred])
    missing_choices = max(0, minimum - len(delivered))
    if any(missing_groups.values()) or missing_choices:
        frame.benefit_exclusions['coverage_below_publication_minimum'] += 1
        # State which group fell short and by how many entries the minimum missed.
        frame.reimbursement_trace['publication_shortfall'] = {
            'groups': {group: count for group, count in missing_groups.items() if count},
            'choices': missing_choices,
        }


def finalize(frame, proof, delivered):
    frame.county_citations = delivered
    frame.reimbursement_trace['decision'] = 'ask-benefit_ready' if delivered else 'ask-benefit_no_action'
    frame.reimbursement_trace['publication'] = proof.ref
    attach_bundle(frame)
    publication_record(frame)


RESULT_KEYS = ('citations', 'edition_stamp', 'recall', 'criteria', 'source_trace')


def result_record(entry, frame):
    record = entry.deliver(RESULT_KEYS)
    record['benefit_reply'] = '；'.join(citation['excerpt'].rstrip('。；') for citation in record.get('citations', []))
    record['expenses_as_of'] = min(frame.demand.at, frame.demand.claim_facts.get('expense_at', frame.demand.at))
    return record


KNOWN_CRITERIA = ('min_covered_nights', 'maximum_refund_wait', 'minimum_receipt_count', 'min_supported_counties', 'county_distance_cap', 'max_receipt_days', 'min_care_minutes', 'minimum_intake_nights', 'min_privacy_review', 'max_external_receipts', 'max_signature_delta', 'max_transition_days', 'min_benefit_floor', 'max_form_gap', 'min_approved_nights', 'min_evidence_lines', 'min_reference_stability', 'max_exemptions', 'max_proof_age')

def attach_bundle(frame):
    status = {'missing': [], 'applied': {}, 'active_release_profiles': len(frame.policy_versions)}
    requested = [field for field in KNOWN_CRITERIA if field in frame.demand.claim_facts]
    for field in requested:
        values = [item['criteria'][field] for item in frame.county_citations if field in item.get('criteria', {})]
        if not values:
            status['missing'].append(field)
            continue
        readings = [proof['observed'] for proof in values]
        status['applied'][field] = {'stage': values[0]['stage'], 'min': min(readings), 'max': max(readings),
                                    'coverage': len(values), 'units': values[0]['units']}
    if requested:
        frame.reimbursement_trace['evidence'] = status


def validate_proof(packet, frame):
    excerpts = packet.get('citations', ())
    if excerpts:
        if any(quote['version'] != excerpts[0]['version'] for quote in excerpts):
            return False
        packet['signed_reference'] = {'revision': excerpts[0]['version'], 'expense_at': packet['expenses_as_of'],
                                      'county': frame.demand.claim_facts.get('county'), 'excerpts': len(excerpts)}
    return True


from ..schema import checksum


def publication_record(frame):
    if not frame.county_citations:
        return
    proof = [value['signed_reference'] for value in frame.county_citations if 'signed_reference' in value]
    origin = {name: frame.policy_versions[name] for name in ('claim_terms', 'reimbursement_notes', 'benefit_evidence', 'claim_answer') if name in frame.policy_versions}
    packet = {'records': proof, 'catalogue': origin, 'scope': frame.demand.scope, 'time': frame.demand.at}
    if proof:
        frame.reimbursement_trace['claim_answer_receipt'] = {'count': len(proof), 'digest': checksum(packet),
                                                         'versions': {key: value['version'] for key, value in origin.items()}}
