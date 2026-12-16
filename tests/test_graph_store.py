import sqlite3
import unittest
from contextlib import closing
import test_zeitgeist
import graph_store as g


class NameMatching(unittest.TestCase):
    def links(self, contacts, accounts):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(g.SCHEMA)
            g.ingest_contacts(db, contacts, 'fixture')
            g.ingest_connections(db, 'thereal', 'member', accounts)
            return {(account, contact): tier for _, account, contact, tier, _ in g.crossref(db)}

    def test_unique_nickname_preserves_surname_and_groups_exact_contact_copies(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave'), ('2','Geoffrey Hargreave'), ('3','Jeffrey Other')],
                                    [('Geoff Hargreave','470'), ('Jeff Other','471')]),
                         {('470','1'):'name_alias', ('470','2'):'name_alias', ('471','3'):'name_alias'})

    def test_exact_account_blocks_second_account_with_alias(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave')],
                                    [('Geoff Hargreave','470'), ('Geoffrey Hargreave','471')]), {('471','1'):'name_1to1'})

    def test_unrelated_name_group_initial_and_surname_typo_do_not_compete(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave'), ('2','Jeffrey Hargreave')],
                                    [('Geoff Hargreave','470'), ('Jeffrey Hargreave','471'), ('G Hargreave','472'), ('Geoff Hargreve','473')]),
                         {('470','1'):'name_alias', ('471','2'):'name_1to1'})

    def test_single_typo_or_transposition_with_exact_other_token(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave'), ('2','Danielle Whitcombe')],
                                    [('Geoffrey Hargreve','1'), ('Daneille Whitcombe','2')]),
                         {('1','1'):'name_fuzzy', ('2','2'):'name_fuzzy'})

    def test_fuzzy_collisions_and_two_changed_tokens_do_not_link(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave'), ('2','Geoffrey Hargreve'), ('3','Danielle Whitcombe')],
                                    [('Geoffrey Hargrave','1'), ('Daneille Whitcome','2')]), {})

    def test_exact_and_fuzzy_platform_accounts_do_not_claim_same_contact(self):
        self.assertEqual(self.links([('1','Geoffrey Hargreave')],
                                    [('Geoffrey Hargreave','1'), ('Geoffrey Hargreve','2')]),
                         {('1','1'):'name_1to1'})

    def test_confirmations_and_rejections_survive_rebuild(self):
        with closing(sqlite3.connect(':memory:')) as db:
            db.executescript(g.SCHEMA)
            g.ingest_contacts(db, [('1','Roderick Fennimore'), ('2','Brian Johnston')], 'fixture')
            g.ingest_connections(db, 'thereal', 'member', [('Roderick Fenimore','1'), ('Brian Johnson','2')])
            db.executemany('INSERT INTO identity_override VALUES (?,?,?,?,?)', [
                ('thereal','1','roderick fennimore','confirm','Roderick Fenimore'),
                ('thereal','2','brian johnston','reject',None)])
            for _ in range(2):
                g.crossref(db)
                self.assertEqual(db.execute('SELECT account, tier FROM link').fetchall(), [('1','id')])
                self.assertEqual(g.display_names(db), {'roderick fennimore':'Roderick Fenimore'})

    def test_competing_contact_names_block_alias(self):
        self.assertEqual(self.links([('1','Steve Other'), ('2','Stephen Other')], [('Steven Other','1')]), {})
