# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The Document Center page (dms/dms/page/dms_center): what each user is shown and
offered, and that the page cannot do more than the form.

Runs as the real people of the approval chain, never as Administrator, because
the page's whole point is to offer each user the right next step."""

import csv
import json
import os
import re
from unittest import mock

import frappe
from frappe.tests import IntegrationTestCase

from dms import manual
from dms.dms.doctype.gmp_document import test_workflow_chain as chain
from dms.dms.doctype.gmp_document.gmp_document import create_revision, delegate_qa_review
from dms.dms.doctype.gmp_document.states import (
    WF_DRAFT,
    WF_PENDING_QA_SUPERVISOR,
    WF_PENDING_SUPERVISOR,
    WF_REVISION,
    WF_UNDER_REVIEW,
)
from dms.dms.page.dms_center.dms_center import (
    check_identity,
    get_approval_route,
    get_document,
    get_home,
    get_manual,
    get_structure,
    get_wizard,
    run_action,
    save_document,
    search_documents,
)

IGNORE_TEST_RECORD_DEPENDENCIES = ["Employee", "Department", "Company", "User"]


class TestDocumentCenter(IntegrationTestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        chain.TestWorkflowChain.setUpClass.__func__(chain.TestWorkflowChain)

    @classmethod
    def tearDownClass(cls):
        frappe.set_user("Administrator")
        chain._purge_docs()
        chain._purge_employees()
        super().tearDownClass()

    def tearDown(self):
        frappe.set_user("Administrator")
        chain._purge_docs()

    # ------------------------------------------------------------------ #
    #  Helpers                                                           #
    # ------------------------------------------------------------------ #

    def _upload(self, content=b"PK\x03\x04 centre"):
        return frappe.get_doc(
            {
                "doctype": "File",
                "file_name": f"centre-{frappe.generate_hash(length=6)}.docx",
                "is_private": 1,
                "content": content + frappe.generate_hash().encode(),
            }
        ).insert(ignore_permissions=True)

    def _values(self, title, **overrides):
        return {
            "document_type": "SOP",
            "department": chain.DEPT,
            "document_name_en": f"GMP-Chain-{title}",
            "document_name_fa": "تست",
            "gmp_impact": "Major",
            "validity_period": "3 Years",
            "word_template": chain.WORD_TEMPLATE,
            "attachment_file": self._upload().file_url,
            **overrides,
        }

    def _create(self, title, send=0, **overrides):
        frappe.set_user(chain.PREPARER)
        return save_document(json.dumps(self._values(title, **overrides)), send=send)["name"]

    def _state(self, name):
        return frappe.db.get_value("GMP Document", name, "workflow_status")

    def _modified(self, name):
        return str(frappe.db.get_value("GMP Document", name, "modified"))

    def _kinds(self, name, user):
        frappe.set_user(user)
        return [action["kind"] for action in get_document(name)["actions"]]

    def _act(self, name, user, action, **kwargs):
        frappe.set_user(user)
        run_action(name, action, self._modified(name), **kwargs)

    # ------------------------------------------------------------------ #
    #  The wizard                                                        #
    # ------------------------------------------------------------------ #

    def test_author_creates_and_sends_in_one_step(self):
        frappe.set_user(chain.PREPARER)
        expected = check_identity("SOP", chain.DEPT)["value"]
        route = get_approval_route(chain.DEPT)
        self.assertIsNone(route["error"])
        self.assertEqual(
            [step["user"] for step in route["value"]],
            [chain.SUPERVISOR, chain.MANAGER, chain.QA_SUP, chain.REG_MGR, chain.MANAGER, chain.QA_APPR],
        )

        name = self._create("Send", send=1)
        self.assertEqual(name, expected)
        doc = frappe.get_doc("GMP Document", name)
        self.assertEqual(doc.workflow_status, WF_PENDING_SUPERVISOR)
        self.assertEqual((doc.prepared_by, doc.pending_with), (chain.PREPARER, chain.SUPERVISOR))

    def test_only_authors_get_the_wizard(self):
        for user in (chain.SUPERVISOR, chain.QA_APPR):
            frappe.set_user(user)
            self.assertFalse(get_home()["can_create"])
            self.assertRaises(frappe.PermissionError, get_wizard)
        frappe.set_user(chain.SUPERVISOR)
        with self.assertRaises(frappe.PermissionError):
            save_document(json.dumps(self._values("NotAuthor")))

    def test_the_wizard_writes_only_its_own_fields(self):
        name = self._create(
            "Fields", workflow_status="Approved", is_active=0, approved_by=chain.PREPARER, prepared_by=chain.QA_APPR
        )
        doc = frappe.get_doc("GMP Document", name)
        self.assertEqual((doc.workflow_status, doc.is_active), (WF_DRAFT, 1))
        self.assertEqual((doc.prepared_by, doc.approved_by), (chain.PREPARER, None))

        values = json.dumps({"document_type": "WI", "department": "Other", "gmp_impact": "Minor"})
        save_document(values, name=name, modified=self._modified(name))
        doc.reload()
        self.assertEqual((doc.document_type, doc.department, doc.gmp_impact), ("SOP", chain.DEPT, "Minor"))

    def test_a_draft_is_not_saved_over_someone_elses_change(self):
        name = self._create("Stale")
        opened = self._modified(name)
        frappe.db.set_value("GMP Document", name, "gmp_impact", "Critical")
        with self.assertRaises(frappe.TimestampMismatchError):
            save_document(json.dumps({"gmp_impact": "Minor"}), name=name, modified=opened)

    def test_route_problems_are_reported_before_sending(self):
        employee = frappe.db.get_value("Employee", {"user_id": chain.PREPARER}, ["name", "reports_to"], as_dict=True)
        frappe.db.set_value("Employee", employee.name, "reports_to", None)
        try:
            frappe.set_user(chain.PREPARER)
            frappe.clear_messages()
            route = get_approval_route(chain.DEPT)
            self.assertIsNone(route["value"])
            self.assertIn("supervisor", route["error"])
            self.assertFalse(frappe.local.message_log, "the message is data, not a popup")
        finally:
            frappe.db.set_value("Employee", employee.name, "reports_to", employee.reports_to)

    def test_references_and_parent_are_saved(self):
        parent = self._create("Parent")
        name = self._create(
            "Child",
            parent_gmp_document=parent,
            references=[{"referenced_document": parent, "reference_type": "References"}],
        )
        frappe.set_user(chain.PREPARER)
        wizard = get_wizard(name)["doc"]
        self.assertEqual(wizard["parent_gmp_document"], parent)
        self.assertEqual(wizard["titles"][parent], "GMP-Chain-Parent")

        data = get_document(name)
        self.assertEqual([row.name for row in data["ancestors"]], [parent])
        self.assertEqual([row["name"] for row in data["references"]], [parent])
        data = get_document(parent)
        self.assertEqual([row.name for row in data["children"]], [name])
        self.assertEqual([row["name"] for row in data["referenced_by"]], [name])

    # ------------------------------------------------------------------ #
    #  Approval                                                          #
    # ------------------------------------------------------------------ #

    def test_each_user_is_offered_only_their_own_step(self):
        name = self._create("Steps", send=1)
        self.assertEqual(self._kinds(name, chain.SUPERVISOR), ["approve", "return"])
        self.assertEqual(self._kinds(name, chain.MANAGER), [])
        self.assertEqual(self._kinds(name, chain.PREPARER), [])

        frappe.set_user(chain.SUPERVISOR)
        self.assertEqual([row.name for row in get_home()["waiting"]], [name])
        self._act(name, chain.SUPERVISOR, "Approve (Supervisor)")
        self.assertEqual(self._state(name), WF_UNDER_REVIEW)
        frappe.set_user(chain.SUPERVISOR)
        self.assertEqual(get_home()["waiting"], [])

    def test_an_approval_applies_only_to_what_was_on_screen(self):
        name = self._create("OnScreen", send=1)
        opened = self._modified(name)
        frappe.db.set_value("GMP Document", name, "gmp_impact", "Critical")
        frappe.set_user(chain.SUPERVISOR)
        with self.assertRaises(frappe.TimestampMismatchError):
            run_action(name, "Approve (Supervisor)", opened)
        self.assertEqual(self._state(name), WF_PENDING_SUPERVISOR)

    def test_someone_elses_step_is_refused(self):
        name = self._create("NotMine", send=1)
        with self.assertRaises(frappe.ValidationError):
            self._act(name, chain.MANAGER, "Approve (Supervisor)")
        self.assertEqual(self._state(name), WF_PENDING_SUPERVISOR)

    def test_a_return_needs_a_reason_and_shows_it_to_the_author(self):
        name = self._create("Return", send=1)
        with self.assertRaises(frappe.ValidationError):
            self._act(name, chain.SUPERVISOR, "Return to Preparer")
        self.assertEqual(self._state(name), WF_PENDING_SUPERVISOR)

        self._act(name, chain.SUPERVISOR, "Return to Preparer", reason="Add the solvents")
        self.assertEqual(self._state(name), WF_REVISION)
        frappe.set_user(chain.PREPARER)
        self.assertEqual(get_wizard(name)["doc"]["returned"]["reason"], "Add the solvents")
        self.assertTrue(get_document(name)["can_edit"])
        self.assertEqual(save_document("{}", name=name, modified=self._modified(name), send=1)["name"], name)
        self.assertEqual(self._state(name), WF_PENDING_SUPERVISOR)

    def test_qa_queue_steps_follow_the_queue(self):
        name = self._create("Queue", send=1)
        frappe.set_user("Administrator")
        frappe.db.set_value("GMP Document", name, "workflow_status", WF_PENDING_QA_SUPERVISOR)
        self.assertIn("delegate", self._kinds(name, chain.QA_SUP))

        frappe.set_user(chain.QA_SUP)
        delegate_qa_review(name, json.dumps([chain.QA_R1, chain.QA_R2]))
        self.assertEqual(self._kinds(name, chain.QA_R1), ["qa_approve", "qa_return"])
        self.assertEqual(self._kinds(name, chain.QA_R2), [])
        self.assertEqual(self._kinds(name, chain.QA_SUP), ["recall", "qa_skip"])

    # ------------------------------------------------------------------ #
    #  Finding documents                                                 #
    # ------------------------------------------------------------------ #

    def test_a_reader_finds_only_what_they_may_read(self):
        draft = self._create("Hidden")
        frappe.set_user(chain.QA_R3)  # same department, not named on the document
        found = search_documents(text="GMP-Chain-Hidden")["rows"]
        self.assertEqual(found, [])
        self.assertNotIn(draft, [row.name for row in get_structure()["rows"]])
        self.assertRaises(frappe.PermissionError, get_document, draft)

    def test_a_child_without_a_visible_parent_is_still_listed(self):
        parent = self._create("SecretParent")
        child = self._create("OpenChild", parent_gmp_document=parent)
        frappe.set_user("Administrator")
        frappe.db.set_value("GMP Document", child, {"docstatus": 1, "workflow_status": "Approved", "is_active": 1})
        frappe.set_user(chain.QA_R3)
        self.assertIn(child, [row.name for row in get_structure()["rows"]])
        self.assertEqual(get_document(child)["ancestors"], [])

    def test_search_treats_wildcards_as_text(self):
        self._create("Plain")
        self.assertEqual(search_documents(text="GMP-Chain%Plain")["rows"], [])
        self.assertEqual(len(search_documents(text="Chain-Plain")["rows"]), 1)

    def test_successor_blocks_a_second_revision(self):
        name = self._create("Revise")
        frappe.set_user("Administrator")
        frappe.db.set_value("GMP Document", name, {"docstatus": 1, "workflow_status": "Approved", "is_active": 1})
        frappe.set_user(chain.PREPARER)
        self.assertTrue(get_document(name)["can_revise"])
        revision = create_revision(name, "Update")
        data = get_document(name)
        self.assertEqual(data["successor"], {"name": revision, "approved": False})
        self.assertFalse(data["can_revise"])

    # ------------------------------------------------------------------ #
    #  Attachments                                                       #
    # ------------------------------------------------------------------ #

    def test_someone_elses_private_file_cannot_be_attached(self):
        """The document's copy is downloadable by everyone named on it, so taking
        any URL would hand out files the author was never allowed to open."""
        frappe.set_user("Administrator")
        secret = self._upload(b"PK secret")
        with self.assertRaises(frappe.PermissionError):
            self._create("Theft", attachment_file=secret.file_url)
        self.assertTrue(frappe.db.exists("File", secret.name))

    def test_attaching_a_shared_file_copies_it(self):
        """A readable file that belongs to another record is not deleted."""
        other = self._create("Owner")
        frappe.set_user(chain.PREPARER)
        shared = self._upload()
        shared.db_set({"attached_to_doctype": "GMP Document", "attached_to_name": other})
        self._create("Copy", attachment_file=shared.file_url)
        self.assertTrue(frappe.db.exists("File", shared.name))

    # ------------------------------------------------------------------ #
    #  Persian                                                           #
    # ------------------------------------------------------------------ #

    def test_persian_translation_keeps_the_placeholders(self):
        path = frappe.get_app_path("dms", "translations", "fa.csv")
        with open(path, encoding="utf-8") as f:
            rows = list(csv.reader(f))
        self.assertTrue(rows)
        self.assertEqual(len({row[0] for row in rows}), len(rows), "a text is translated twice")
        for source, translated in rows:
            self.assertTrue(translated.strip(), source)
            self.assertEqual(
                sorted(re.findall(r"\{\d\}", source)), sorted(re.findall(r"\{\d\}", translated)), source
            )

    def test_every_text_on_the_page_is_translated(self):
        """Common words such as Save are left to the other apps. Their source
        files are read, because the compiled ones exist only after a build."""
        from frappe.gettext.translate import get_catalog

        with open(frappe.get_app_path("dms", "translations", "fa.csv"), encoding="utf-8") as f:
            known = {row[0] for row in csv.reader(f)}
        for app in ("frappe", "erpnext"):
            for message in get_catalog(app, "fa"):
                if message.id and message.string and not message.fuzzy:
                    known.add(message.id if isinstance(message.id, str) else message.id[0])
        missing = set()
        root = frappe.get_app_path("dms", "public", "js", "dms_center")
        for folder, _dirs, files in os.walk(root):
            for file in files:
                if not file.endswith((".vue", ".js")):
                    continue
                with open(os.path.join(folder, file), encoding="utf-8") as f:
                    for _quote, text in re.findall(r"""__\(\s*(["'])((?:\\.|(?!\1).)*)\1""", f.read(), re.S):
                        if text.replace("\\'", "'") not in known:
                            missing.add(text)
        self.assertFalse(missing)

    # ------------------------------------------------------------------ #
    #  The user manual                                                   #
    # ------------------------------------------------------------------ #

    def test_manual_has_a_picture_for_every_reference(self):
        frappe.set_user(chain.PREPARER)
        pages = get_manual()["pages"]
        self.assertEqual(pages[0]["slug"], "start")
        shown = set()
        for page in pages:
            self.assertTrue(page["title"])
            self.assertNotIn("../", page["html"])
            shown |= set(re.findall(r'src="/assets/dms/([^"]+)"', page["html"]))
        folder = frappe.get_app_path("dms", "public")
        self.assertTrue(shown)
        for path in shown:
            self.assertTrue(os.path.exists(os.path.join(folder, path)), path)
        # and none is shipped for nothing
        pictures = os.listdir(os.path.join(folder, "manual", "fa"))
        self.assertEqual({os.path.basename(path) for path in shown}, set(pictures))

    def test_publishing_without_the_wiki_app_does_nothing(self):
        with mock.patch.object(manual, "_has_wiki", return_value=False):
            manual.publish_to_wiki()
            self.assertIsNone(manual.get_wiki_url())

    def test_wiki_copy_belongs_to_the_site(self):
        if not frappe.db.exists("DocType", "Wiki Document"):
            self.skipTest("the Wiki app is not installed")
        manual.publish_to_wiki()

        def page(slug):
            return frappe.db.get_value("Wiki Document", {"route": f"{manual.WIKI_ROUTE}/{slug}"})

        def content(slug):
            return frappe.db.get_value("Wiki Document", page(slug), "content")

        edited = frappe.get_doc("Wiki Document", page("start"))
        edited.content = "Our own text"
        edited.save()
        frappe.delete_doc("Wiki Document", page("phone"))

        pages = manual.get_pages()
        for item in pages:
            item.content += "\nNew in this release."
        with mock.patch.object(manual, "get_pages", return_value=pages):
            manual.publish_to_wiki()
        self.assertEqual(content("start"), "Our own text")
        self.assertFalse(page("phone"))
        self.assertIn("New in this release.", content("create"))
