import json
from pathlib import Path
from unittest import TestCase

from careclaimdocs.schema import BenefitQuestion, BenefitClause, CountyReview
from careclaimdocs.claim_answer import service
from careclaimdocs.claim_answer import publication as engine


DATA = json.loads((Path(__file__).resolve().parents[1] / 'sample_data' / 'cross_county_care_rules.json').read_text(encoding='utf-8'))
ROWS = DATA['seed']['operations']['claim_answer']
BASE_FACTS = ('county', 'expense_at')
CLOCK = DATA['demand']['at']


def incoming(at=CLOCK, limit=5, **claim_facts):
    request = DATA['demand'] | {'at': at, 'limit': limit,
                                'facts': {name: value for name, value in DATA['demand']['facts'].items()
                                          if name in BASE_FACTS} | claim_facts}
    return CountyReview(BenefitQuestion.parse(request))


class TestBusinessRules(TestCase):
    def test_reject_duplicate_references(self):
        # TRAP-14: same sheet has two competing updates for a single business key.
        updates = [ROWS[0], ROWS[0]]
        stored, denied = service.apply_patch([], updates, 1)
        self.assertEqual(stored, [])
        self.assertEqual([row['code'] for row in denied], ['duplicate_patch_key'] * 2)

    def test_all_supplied_rows_round_trip(self):
        stored, denied = service.apply_patch([], ROWS, 1)
        self.assertEqual(denied, [])
        self.assertEqual(len(stored), len(ROWS))
        actual = [type(row['ref']) for row in stored]
        self.assertEqual(actual, [str] * len(ROWS))

    def test_tombstone_writes_one_record(self):
        stored, _ = service.apply_patch([], ROWS, 1)
        after, denied = service.apply_patch(stored, [{'ref': ROWS[0]['ref'], 'delete': True}], 2)
        self.assertEqual(denied, [])
        self.assertEqual(len(after), len(stored) - 1)
        self.assertNotIn(ROWS[0]['ref'], {row['ref'] for row in after})


    def test_empty_decision(self):
        # TRAP-43: a result with no entries has an explicit empty business action.
        result = incoming()
        service.evaluate(result, ROWS)
        self.assertEqual(result.county_citations, [])
        self.assertTrue(result.reimbursement_trace['decision'].endswith('_no_action'))

    def test_output_rejects_below_minimum(self):
        result = incoming()
        result.citeable_clauses['weak'] = BenefitClause('weak', 'evidence', 'one', {}).vote('match', -1.)
        service.evaluate(result, ROWS)
        self.assertEqual(result.benefit_exclusions['below_evidence_floor'], 1)
        self.assertEqual(result.county_citations, [])

    def test_publication_respects_group_cap(self):
        result = incoming()
        result.citeable_clauses = {ref: BenefitClause(ref, 'available', 'north', {}).vote('match', float(score))
                          for score, ref in enumerate(('key-a', 'key-b', 'key-c'), 1)}
        service.evaluate(result, [dict(ROWS[0], group_cap=1)])
        self.assertEqual([row['ref'] for row in result.county_citations], ['key-c'])
        self.assertEqual(result.benefit_exclusions['publication_group_limit'], 2)

    def test_relevance_keeps_main_clause_ahead_of_later_notice(self):
        # A later-effective notice cannot displace a more relevant main clause
        # when the quota is tight.
        result = incoming(limit=1)
        result.citeable_clauses = {
            'main': BenefitClause('main', 'main', 'north', {'edition_stamp': 100}).vote('match', 3.),
            'notice': BenefitClause('notice', 'notice', 'south', {'edition_stamp': 500}).vote('match', 2.),
        }
        service.evaluate(result, [ROWS[0]])
        self.assertEqual([row['ref'] for row in result.county_citations], ['main'])

    def test_relevant_later_notice_still_enters(self):
        result = incoming(limit=2)
        result.citeable_clauses = {
            'main': BenefitClause('main', 'main', 'north', {'edition_stamp': 100}).vote('match', 3.),
            'notice': BenefitClause('notice', 'notice', 'south', {'edition_stamp': 500}).vote('match', 2.5),
        }
        service.evaluate(result, [ROWS[0]])
        self.assertEqual([row['ref'] for row in result.county_citations], ['main', 'notice'])

    def test_weak_clause_does_not_consume_quota_before_relevant_one(self):
        # A weak clause that still clears ordering must not take a slot a
        # relevant clause needs; it is eliminated by the floor.
        result = incoming(limit=1)
        result.citeable_clauses = {
            'weak': BenefitClause('weak', 'weak', 'south', {'edition_stamp': 900}).vote('match', -1.),
            'strong': BenefitClause('strong', 'strong', 'north', {'edition_stamp': 100}).vote('match', 3.),
        }
        service.evaluate(result, [dict(ROWS[0], min_score=0)])
        self.assertEqual(result.benefit_exclusions['below_evidence_floor'], 1)
        self.assertEqual([row['ref'] for row in result.county_citations], ['strong'])

    def test_relevance_keeps_main_clause_over_mandatory_group(self):
        # A mandatory group cannot evict a more relevant main clause under a
        # tight quota; the group shortfall is reported instead.
        result = incoming(limit=1)
        result.citeable_clauses = {
            'main': BenefitClause('main', 'main', 'north', {}).vote('match', 3.),
            'notice': BenefitClause('notice', 'notice', 'south', {}).vote('match', 2.),
        }
        service.evaluate(result, [dict(ROWS[0], mandatory_group='south', minimum_choices=1, min_score=0)])
        self.assertEqual([row['ref'] for row in result.county_citations], ['main'])
        self.assertEqual(result.reimbursement_trace['publication_shortfall']['groups'], {'south': 1})

    def test_shortfall_reports_group_and_count(self):
        result = incoming(limit=1)
        result.citeable_clauses = {
            'only': BenefitClause('only', 'only', 'south', {}).vote('match', 2.),
        }
        service.evaluate(result, [dict(ROWS[0], mandatory_group='north', minimum_choices=2)])
        self.assertEqual(result.benefit_exclusions['coverage_below_publication_minimum'], 1)
        shortfall = result.reimbursement_trace['publication_shortfall']
        self.assertEqual(shortfall['groups'], {'north': 1})
        self.assertEqual(shortfall['choices'], 1)

