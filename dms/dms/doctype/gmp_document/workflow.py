# Copyright (c) 2026, ErenAydin - GMP DMS Module
# License: MIT
"""The approval chain (WorkflowMixin): resolving the actors, stamping each stage,
handing the task on, the sequential QA review queue, and the progress shown on the
form. Human transitions belong to Frappe's Workflow engine — the states,
transitions and per-actor conditions are declared in install.py; this module reacts
to the resulting workflow_status changes.

  Draft / Revision Requested ── Submit for Approval ──► Pending Supervisor Approval
  Pending Supervisor Approval ── Approve (Supervisor) ──► Under Review
  Under Review ── Approve as Reviewer ──► Pending QA Supervisor
  Pending QA Supervisor ── Approve (QA Supervisor) ──► Pending Regulatory Validation
  Pending QA Supervisor ── delegate_qa_review() ──► QA Review In Progress
  QA Review In Progress ── queue engine (all reviews done) ──► Pending Regulatory Validation
  Pending Regulatory Validation ── Validate (Regulatory) ──► Pending Manager Approval
  Pending Manager Approval ── Approve (Manager) ──► Pending Final QA Approval
  Pending Final QA Approval ── Publish ──► Approved (docstatus=1)

Every stage also has a one-level "Return …" transition (see _RETURN_EDGES)."""

import os

import frappe
from frappe import _
from frappe.utils import cint, cstr, get_datetime, getdate, now_datetime

from dms.dms import storage

from .permissions import _is_unrestricted
from .signatures import _resolve_signature_file
from .states import (
    _PROGRESS_STAGES,
    PROXY_ROLE,
    QA_APPROVED,
    QA_AWAITING,
    QA_OPEN_STATUSES,
    QA_QUEUED,
    QA_RETURNED,
    QA_SKIPPED,
    QA_SUPERSEDED,
    _RETURN_EDGES,
    _STAGE_OF_STATE,
    _STAGE_STAMPS,
    _STATE_WRITE_ACTOR,
    WF_APPROVED,
    WF_DRAFT,
    WF_OBSOLETE,
    WF_PENDING_FINAL_QA,
    WF_PENDING_MANAGER,
    WF_PENDING_QA_SUPERVISOR,
    WF_PENDING_REGULATORY,
    WF_PENDING_SUPERVISOR,
    WF_QA_IN_PROGRESS,
    WF_REVISION,
    WF_REVISION_CANCELLED,
    WF_UNDER_REVIEW,
    _full_names,
    _is_pending_effective,
)


class WorkflowMixin:
    def _resolve_stage_actor_if_missing(self):
        """Safety net for documents that entered the pipeline before v1.3 (or
        whose settings changed mid-flight): when a transition lands on a stage
        whose settings-sourced actor was never resolved, resolve it now rather
        than stranding the document in a state nobody is allowed to act on."""
        before = self.get_doc_before_save()
        if not before or before.workflow_status == self.workflow_status:
            return
        needed = {
            WF_PENDING_QA_SUPERVISOR: ("qa_supervisor", _("QA Supervisor")),
            WF_PENDING_REGULATORY: ("regulatory_manager", _("Regulatory Manager")),
            WF_PENDING_FINAL_QA: ("qa_approver", _("QA Approver")),
        }.get(self.workflow_status)
        if not needed or self.get(needed[0]):
            return

        from dms.dms.doctype.dms_settings.dms_settings import resolve_department_actors

        fieldname, label = needed
        actor = resolve_department_actors(self.department).get(fieldname)
        if not actor:
            frappe.throw(
                _("No {0} is configured for department {1}. Set it in DMS Settings.").format(
                    label, frappe.bold(self.department or "?")
                ),
                title=_("Routing Failed"),
            )
        self.set(fieldname, actor)

    def _resolve_workflow_actors_on_submit_for_approval(self):
        """Dynamic routing: when the preparer submits the draft for approval
        (Draft/Revision Requested → Pending Supervisor Approval), resolve and
        freeze every workflow actor onto the document:

          supervisor  — the preparer's direct supervisor (Employee.reports_to)
          reviewer    — the supervisor's own manager; also acts later as the
                        Manager in the post-QA approval step
          qa_supervisor / regulatory_manager / qa_approver — from DMS Settings
                        (per-department override, else global default)

        Resolution runs inside validate() so the actors land in the same save
        that performs the transition, and a failure aborts it with a precise
        message. Re-submitting after a revision re-resolves, picking up org
        chart or settings changes."""
        before = self.get_doc_before_save()
        entering = (
            self.workflow_status == WF_PENDING_SUPERVISOR
            and before is not None
            and before.workflow_status in (WF_DRAFT, WF_REVISION)
        )
        if not entering:
            return

        self.update(resolve_approval_route(self.prepared_by, self.department))

    def _stamp_approver(self):
        """Record the QA approver (and timestamp) if not already set.

        Idempotent: when the on_update workflow side-effect already stamped
        approved_by, this only tops up the Date mirror; otherwise it stamps the
        whole stage from the submitting session user. Either way approved_by is
        guaranteed populated before the signature render so the approver's
        signature is embedded in the PDF."""
        if not self.approved_by and not self.is_new():
            self._stamp_stage("qa_approver", frappe.session.user)
            return

        # Fallbacks for the paths db_set cannot serve (a brand-new document) and
        # for documents whose approval predates the timeline fields.
        if not self.approved_by:
            self.approved_by = frappe.session.user
        if not self.approved_on:
            self.approved_on = now_datetime()
        if not self.qa_approver_date:
            self.qa_approver_date = getdate(self.approved_on)
        if not self.is_new():
            self.db_set(
                {
                    "approved_by": self.approved_by,
                    "approved_on": self.approved_on,
                    "qa_approver_date": self.qa_approver_date,
                },
                update_modified=False,
            )

    def _apply_workflow_side_effects(self):
        """Stamp audit fields and shuffle ToDos when workflow_status changes.

        Human transitions are performed by Frappe's native Workflow engine
        (the "Actions" menu); this hook supplies the GMP bookkeeping the
        engine does not: per-stage who/when stamps, timeline comments for the
        forward AND reverse paths, and the task hand-off along the chain
        (preparer → supervisor → reviewer → QA supervisor → manager →
        regulatory → QA approver). Per-actor authorisation is enforced
        separately by the transition `condition` expressions in install.py.
        The sequential QA queue's own state changes bypass save (db_set in
        the queue engine), so they do their bookkeeping inline, not here.
        """
        before = self.get_doc_before_save()
        if not before:
            return  # initial insert — no transition to react to

        prev = before.workflow_status
        curr = self.workflow_status
        if prev == curr:
            return

        actor = frappe.session.user

        # A return's reason stays on the form for whoever has to address it,
        # and goes once the document moves on — so a later return recorded
        # without one can never be logged under the earlier actor's words.
        if (prev, curr) not in _RETURN_EDGES and self.last_revision_request:
            self.db_set("last_revision_request", None, update_modified=False)

        # ---------------- forward path ---------------- #
        if curr == WF_PENDING_SUPERVISOR and prev in (WF_DRAFT, WF_REVISION):
            # Preparer submitted for approval; actors were resolved in
            # validate() during this same save.
            self._stamp_stage("preparer", actor)
            self.add_comment(
                "Workflow",
                _("Submitted for approval by {0} — routed to supervisor {1}").format(actor, self.supervisor),
            )
            _close_open_todos(self, allocated_to=self.prepared_by)
            _create_todo(self, self.supervisor, _("Supervisor approval — GMP Document {0}").format(self.name))

        elif curr == WF_UNDER_REVIEW and prev == WF_PENDING_SUPERVISOR:
            self._stamp_stage("supervisor", actor)
            self.add_comment("Workflow", _("Supervisor approved — forwarded to reviewer {0}").format(self.reviewer))
            _close_open_todos(self, allocated_to=self.supervisor)
            _create_todo(self, self.reviewer, _("Review GMP Document {0}").format(self.name))

        elif curr == WF_PENDING_QA_SUPERVISOR and prev == WF_UNDER_REVIEW:
            self._stamp_stage("reviewer", actor)
            self.add_comment("Workflow", _("Reviewer approved — forwarded to QA Supervisor {0}").format(self.qa_supervisor))
            _close_open_todos(self, allocated_to=self.reviewer)
            _create_todo(self, self.qa_supervisor, _("QA Supervisor — approve or delegate review of {0}").format(self.name))

        elif curr == WF_PENDING_REGULATORY and prev == WF_PENDING_QA_SUPERVISOR:
            # QA Supervisor approved directly, without delegating a queue (or
            # past a halted one — retire any rows still queued from it).
            self._stamp_stage("qa_supervisor", actor)
            self._supersede_open_qa_rows()
            self.add_comment("Workflow", _("QA Supervisor approved — forwarded to Regulatory {0}").format(self.regulatory_manager))
            _close_open_todos(self, allocated_to=self.qa_supervisor)
            _create_todo(self, self.regulatory_manager, _("Regulatory validation — GMP Document {0}").format(self.name))

        elif curr == WF_PENDING_MANAGER and prev == WF_PENDING_REGULATORY:
            self._stamp_stage("regulatory", actor)
            self.add_comment("Workflow", _("Regulatory validated — forwarded to Manager {0}").format(self.reviewer))
            _close_open_todos(self, allocated_to=self.regulatory_manager)
            _create_todo(self, self.reviewer, _("Manager approval — GMP Document {0}").format(self.name))

        elif curr == WF_PENDING_FINAL_QA and prev == WF_PENDING_MANAGER:
            self._stamp_stage("manager", actor)
            self.add_comment("Workflow", _("Manager approved — forwarded to QA Approver {0}").format(self.qa_approver))
            _close_open_todos(self, allocated_to=self.reviewer)
            _create_todo(self, self.qa_approver, _("Final QA authorization — publish GMP Document {0}").format(self.name))

        elif curr == WF_APPROVED:
            # Final QA published (this save also auto-submits the document).
            self._stamp_stage("qa_approver", actor)
            self.add_comment("Workflow", _("Final QA authorization granted — document published"))
            _close_open_todos(self, allocated_to=self.qa_approver)

        # ------------- QA delegation recall ------------- #
        elif prev == WF_QA_IN_PROGRESS and curr == WF_PENDING_QA_SUPERVISOR:
            # Manual "Recall Delegation" by the QA Supervisor. (The queue
            # engine's own returns bypass save, so only the human action
            # arrives here.)
            self._supersede_open_qa_rows()
            self.add_comment("Workflow", _("QA delegation recalled by {0}").format(actor))
            _create_todo(self, self.qa_supervisor, _("QA Supervisor — approve or delegate review of {0}").format(self.name))

        # ---------------- reverse path ---------------- #
        elif (prev, curr) in _RETURN_EDGES:
            from_field, to_field, todo_msg = _RETURN_EDGES[(prev, curr)]
            self._stamp_revision_request(actor)
            _close_open_todos(self, allocated_to=self.get(from_field))
            _create_todo(self, self.get(to_field), _(todo_msg).format(self.name))

        elif curr == WF_REVISION_CANCELLED:
            # Draft revision abandoned. Terminal: the record is retained for
            # audit (on_trash blocks deletion) and the revised document remains
            # the effective version — it was never touched by this draft.
            self.db_set("is_active", 0, update_modified=False)
            self.add_comment(
                "Workflow",
                _("Revision cancelled by {0} — {1} remains the effective version.").format(
                    actor, self.revision_of or _("the approved predecessor")
                ),
            )
            self._supersede_open_qa_rows()
            for assignee in (
                self.prepared_by,
                self.supervisor,
                self.reviewer,
                self.qa_supervisor,
                self.regulatory_manager,
                self.qa_approver,
            ):
                _close_open_todos(self, allocated_to=assignee)
            if self.revision_of:
                try:
                    frappe.get_doc("GMP Document", self.revision_of).add_comment(
                        "Info",
                        _("Draft revision {0} was cancelled; this version remains effective.").format(
                            self.name
                        ),
                    )
                except Exception:
                    frappe.log_error(
                        frappe.get_traceback(),
                        "GMP Document: revision-cancelled comment on predecessor failed",
                    )

    def _stamp_stage(self, stage, actor):
        """Record the completion of one approval stage: who performed it, the
        precise timestamp, the report-friendly Date mirror, and — when the
        actor stood in for the assigned role-holder — the delegation.

        `<stage>_approved_by` always names the user who ACTUALLY acted, which
        is what 21 CFR Part 11 requires of an electronic signature record;
        `<stage>_on_behalf_of` names the role-holder they acted for. Only the
        signature follows the represented person, so the printed signature
        block reads as the assigned approver's — with the delegation stated on
        the document beside it, never in place of it."""
        spec = _STAGE_STAMPS[stage]
        stamped_at = now_datetime()
        values = {spec["on"]: stamped_at, spec["date"]: getdate(stamped_at)}
        if spec["by"]:
            values[spec["by"]] = actor

        signer = actor
        assigned = self.get(spec["actor"])
        delegated = bool(assigned and assigned != actor and _acts_on_behalf(actor))
        if delegated:
            signer = assigned
            if spec["on_behalf"]:
                values[spec["on_behalf"]] = assigned
        self.db_set(values, update_modified=False)

        if delegated:
            self.add_comment(
                "Workflow",
                _("{0} acted as {1} on behalf of {2}.").format(
                    actor, _(spec["label"]), assigned
                ),
            )

        if spec["signature"]:
            self._snapshot_signature(spec["signature"], signer)

    def _snapshot_signature(self, fieldname, user):
        """Freeze the signature image applied at a stage onto the document, by
        COPYING it into a file this document owns (in the DMS storage).

        It must be a copy, never a reference to the Employee's own File.
        Frappe's global `attach_files_to_document` hook claims any *unattached*
        File named by an Attach Image field, so pointing these fields at the
        employee's signature re-parented it here, and deleting this document
        then deleted that employee's signature for every future document too.

        Copying is also the truthful thing for a controlled record: the bytes
        that were actually applied at this stage stay with the document even
        after the employee replaces their signature.

        A user without a usable signature leaves the field empty — the same
        graceful degradation the PDF render has always had."""
        signature = _resolve_signature_file(user)
        if not signature:
            return

        try:
            content = storage.read_frappe_file(signature.file)
        except Exception:
            frappe.log_error(
                f"Could not read signature {signature.url} for {user}\n{frappe.get_traceback()}",
                "GMP Document: signature snapshot failed",
            )
            return

        ext = os.path.splitext(signature.file.file_name or "")[1].lower() or ".png"
        url = storage.put(self.name, f"{self.name}-{fieldname}{ext}", content)
        self.db_set(fieldname, url, update_modified=False)

    def _stamp_ceo_authorization(self):
        """Stamp the CEO authorization block at publication.

        The CEO is resolved from DMS Settings (per-department override, else
        the global default) and is entirely optional — a site whose documents
        carry no CEO sign-off simply leaves it unset and the block stays empty
        and hidden. The name is captured as text alongside the User link so the
        controlled record keeps the name that was in force at publication even
        if the user is later renamed, replaced or disabled."""
        if self.ceo:
            return  # already stamped (re-render / re-submit)

        from dms.dms.doctype.dms_settings.dms_settings import resolve_department_actors

        ceo = resolve_department_actors(self.department).get("ceo")
        if not ceo:
            return

        self.db_set(
            {
                "ceo": ceo,
                "ceo_name": frappe.db.get_value("User", ceo, "full_name") or ceo,
                "ceo_date": getdate(now_datetime()),
            },
            update_modified=False,
        )
        self._snapshot_signature("ceo_signature", ceo)

    def _stamp_revision_request(self, actor):
        """Record who/when on a revision request. The reason is stored by
        set_return_reason() — the form prompts for it when a Return action is
        chosen — before apply_workflow reloads the document from the database."""
        self.db_set(
            {"last_revision_by": actor, "last_revision_on": now_datetime()}, update_modified=False
        )
        reason = (self.last_revision_request or "").strip()
        self.add_comment(
            "Workflow",
            _("Revision requested by {0}: {1}").format(actor, reason or _("(no reason given)")),
        )

    def _pending_actor(self):
        """The user the document is waiting on right now, or None once it has
        left the approval chain (approved, obsolete, cancelled revision). In
        the delegated QA review it is the reviewer at the head of the queue."""
        if self.docstatus != 0:
            return None
        if self.workflow_status == WF_QA_IN_PROGRESS:
            head = self._qa_queue_head()
            if head:
                return head.reviewer
        stage = _STAGE_OF_STATE.get(self.workflow_status)
        return self.get(_STAGE_STAMPS[stage]["actor"]) if stage else None

    def _refresh_pending(self, moved=False):
        """Keep pending_with / pending_since in step with the workflow, for the
        list's "Waiting On" column and filter. ``moved`` means the document
        just changed hands, which restarts the clock even when the same person
        holds the next stage (the reviewer acts again as Manager)."""
        who = self._pending_actor()
        if who == self.pending_with and not moved:
            return
        self.db_set(
            {
                "pending_with": who,
                "pending_with_name": _full_names([who]).get(who) if who else None,
                "pending_since": now_datetime() if who else None,
            },
            update_modified=False,
        )

    def _approval_progress(self):
        """The approval chain as the form's progress bar draws it: every stage
        with its person and status (done / current / upcoming / skipped), the
        QA review queue, the latest return and how the chain ended."""
        state = self.workflow_status
        if self.docstatus == 2 or state == WF_OBSOLETE:
            end = "obsolete"
        elif state == WF_REVISION_CANCELLED:
            end = "cancelled"
        elif self.docstatus == 1:
            end = "pending_effective" if _is_pending_effective(self) else "approved"
        else:
            end = None
        current = _STAGE_OF_STATE.get(state) if self.docstatus == 0 else None
        stage_keys = [stage for stage, _states in _PROGRESS_STAGES]
        current_index = stage_keys.index(current) if current else None
        if current is None and end is None:
            # A state the site added to its workflow: the stamps tell how far
            # the document has come.
            current_index = self._first_unstamped_stage(stage_keys)

        steps = []
        for index, stage in enumerate(stage_keys):
            spec = _STAGE_STAMPS[stage]
            assigned = self.get(spec["actor"])
            at = self.get(spec["on"])
            if self.docstatus == 1 or end == "obsolete":
                status = "done"
            elif current_index is None:
                # A cancelled revision: only the stages it actually reached.
                status = "done" if at else "skipped"
            elif index < current_index:
                status = "done"
            else:
                status = "current" if index == current_index else "upcoming"
            done = status == "done"
            acted_by = (self.get(spec["by"]) if spec["by"] else assigned) if done and at else None
            steps.append(
                {
                    "stage": stage,
                    "label": _(spec["label"]),
                    "status": status,
                    "user": acted_by or assigned,
                    "on_behalf_of": (self.get(spec["on_behalf"]) if spec["on_behalf"] else None) if done else None,
                    # A stamp left from an earlier pass (before a return) is
                    # not this pass's completion.
                    "at": at if done else None,
                }
            )

        queue = [
            {"user": row.reviewer, "status": row.status, "at": row.completed_on, "comments": row.comments}
            for row in self._current_round_rows()
            if row.status != QA_SUPERSEDED
        ]
        returned = None
        if self.last_revision_request and self.docstatus == 0:
            returned = {
                "user": self.last_revision_by,
                "at": self.last_revision_on,
                "reason": self.last_revision_request,
            }

        names = _full_names(
            [s["user"] for s in steps]
            + [s["on_behalf_of"] for s in steps]
            + [q["user"] for q in queue]
            + [self.pending_with, returned and returned["user"]]
        )
        for item in steps + queue + ([returned] if returned else []):
            item["user_name"] = names.get(item["user"]) if item["user"] else None
        for step in steps:
            step["on_behalf_of_name"] = names.get(step["on_behalf_of"]) if step["on_behalf_of"] else None

        done_count = sum(step["status"] == "done" for step in steps)
        # Each finished reviewer of a delegated QA review moves the bar too,
        # although the QA Supervisor stage stays open until the last one.
        part = 0
        if state == WF_QA_IN_PROGRESS and queue:
            part = sum(row["status"] in (QA_APPROVED, QA_SKIPPED) for row in queue) / len(queue)

        return {
            "state": state,
            "steps": steps,
            "done_count": done_count,
            "percent": int(100 * (done_count + part) / len(steps)),
            "qa_queue": queue,
            "returned": returned,
            "pending": {
                "user": self.pending_with,
                "user_name": names.get(self.pending_with),
                "since": self.pending_since,
            }
            if self.pending_with and self.docstatus == 0
            else None,
            "end": end,
            "effective_date": self.effective_date,
        }

    def _first_unstamped_stage(self, stage_keys):
        """Index of the first stage nobody has completed since the document was
        last sent. Stamps of an earlier pass, before a return, do not count."""
        sent = self.submitted_on and get_datetime(self.submitted_on)
        if not sent:
            return 0
        for index, stage in enumerate(stage_keys):
            at = self.get(_STAGE_STAMPS[stage]["on"])
            if not at or get_datetime(at) < sent:
                return index
        return len(stage_keys) - 1

    def _server_transition(self, next_state, comment):
        """Engine-driven state change + audit comment. db_set keeps it out of
        the Workflow engine's transition validation (there is intentionally no
        manual transition for these edges)."""
        self.db_set("workflow_status", next_state, update_modified=False)
        self.add_comment("Workflow", comment)
        self._refresh_pending(moved=True)
        # db_set does not tell open screens, a save does.
        self.notify_update()

    def _current_qa_round(self):
        return max((cint(r.round) for r in self.qa_reviews), default=0)

    def _current_round_rows(self):
        rnd = self._current_qa_round()
        return [r for r in self.qa_reviews if cint(r.round) == rnd]

    def _qa_queue_head(self):
        """The single row currently awaiting review, or None."""
        for row in self._current_round_rows():
            if row.status == QA_AWAITING:
                return row
        return None

    def _supersede_open_qa_rows(self):
        """Close every open queue row (any round) and its reviewer's task.
        Rows are retained with status Superseded — the audit record of a
        recalled or cancelled delegation."""
        for row in self.qa_reviews:
            if row.status in QA_OPEN_STATUSES:
                _unassign_queue_reviewer(self, row.reviewer)
                frappe.db.set_value(
                    "GMP QA Review", row.name,
                    {"status": QA_SUPERSEDED, "completed_on": now_datetime()},
                    update_modified=False,
                )
                row.status = QA_SUPERSEDED

    def _activate_next_qa_reviewer(self):
        """Hand the task to the next Queued row of the current round. Returns
        the activated row, or None when the queue is drained."""
        for row in self._current_round_rows():
            if row.status == QA_QUEUED:
                frappe.db.set_value(
                    "GMP QA Review", row.name,
                    {"status": QA_AWAITING, "assigned_on": now_datetime()},
                    update_modified=False,
                )
                row.status = QA_AWAITING
                _assign_queue_reviewer(
                    self, row.reviewer,
                    _("QA review (sequential queue) — GMP Document {0}").format(self.name),
                )
                self.add_comment(
                    "Workflow",
                    _("QA review task handed to {0}").format(row.reviewer),
                )
                self._refresh_pending(moved=True)
                return row
        return None

    def _finish_qa_queue(self):
        """The current round has no Queued/Awaiting rows left. Advance to
        Regulatory if at least one reviewer actually approved; a round that
        ended with zero approvals (everyone skipped) goes back to the QA
        Supervisor — a skipped-out queue must never count as a completed
        review."""
        rows = self._current_round_rows()
        approvals = [r for r in rows if r.status == QA_APPROVED]
        if approvals:
            self.db_set("qa_review_complete", 1, update_modified=False)
            # QA clearance came from the delegated queue rather than a single
            # click, so the stage is stamped to the QA Supervisor who owns the
            # delegation — not to the session user, who is merely the last
            # reviewer in the queue. The individual reviewers and their verdicts
            # stay on the qa_reviews rows.
            self._stamp_stage("qa_supervisor", self.qa_supervisor)
            self._server_transition(
                WF_PENDING_REGULATORY,
                _("All delegated QA reviews completed ({0} approved, {1} skipped) — forwarded to Regulatory {2}").format(
                    len(approvals),
                    len([r for r in rows if r.status == QA_SKIPPED]),
                    self.regulatory_manager,
                ),
            )
            _create_todo(self, self.regulatory_manager, _("Regulatory validation — GMP Document {0}").format(self.name))
        else:
            self._server_transition(
                WF_PENDING_QA_SUPERVISOR,
                _("QA review round ended without any completed review — returned to QA Supervisor {0}").format(
                    self.qa_supervisor
                ),
            )
            _create_todo(self, self.qa_supervisor, _("QA Supervisor — approve or delegate review of {0}").format(self.name))


def resolve_approval_route(prepared_by, department):
    """Who approves a document of ``prepared_by`` for ``department``, as
    {actor field: user}. Throws, naming what is missing, when a stage has nobody.
    See _resolve_workflow_actors_on_submit_for_approval for the rules."""

    def _employee_of(user, label):
        emp = frappe.db.get_value(
            "Employee",
            {"user_id": user, "status": "Active"},
            ["name", "employee_name", "reports_to"],
            as_dict=True,
        )
        if not emp:
            frappe.throw(
                _("{0} {1} has no active Employee record, so the approval chain cannot be resolved.").format(
                    label, frappe.bold(user)
                ),
                title=_("Routing Failed"),
            )
        return emp

    def _user_of_employee(employee_id, label):
        user_id = frappe.db.get_value("Employee", employee_id, "user_id")
        if not user_id:
            frappe.throw(
                _("Employee {0} ({1}) is not linked to a User, so they cannot act in the workflow.").format(
                    frappe.bold(employee_id), label
                ),
                title=_("Routing Failed"),
            )
        return user_id

    preparer_emp = _employee_of(prepared_by, _("Preparer"))
    if not preparer_emp.reports_to:
        frappe.throw(
            _("Employee {0} has no supervisor (Reports To is empty). Set it on the Employee record.").format(
                frappe.bold(preparer_emp.employee_name or preparer_emp.name)
            ),
            title=_("Routing Failed"),
        )
    supervisor = _user_of_employee(preparer_emp.reports_to, _("Supervisor"))

    supervisor_reports_to = frappe.db.get_value("Employee", preparer_emp.reports_to, "reports_to")
    if not supervisor_reports_to:
        frappe.throw(
            _("Supervisor {0} has no manager (Reports To is empty on their Employee record), so no Reviewer can be resolved.").format(
                frappe.bold(supervisor)
            ),
            title=_("Routing Failed"),
        )
    reviewer = _user_of_employee(supervisor_reports_to, _("Reviewer / Manager"))

    from dms.dms.doctype.dms_settings.dms_settings import resolve_department_actors

    actors = resolve_department_actors(department)
    for fieldname, label in (
        ("qa_supervisor", _("QA Supervisor")),
        ("regulatory_manager", _("Regulatory Manager")),
        ("qa_approver", _("QA Approver")),
    ):
        if not actors.get(fieldname):
            frappe.throw(
                _("No {0} is configured for department {1}. Set it in DMS Settings.").format(
                    label, frappe.bold(department or "?")
                ),
                title=_("Routing Failed"),
            )

    return {
        "supervisor": supervisor,
        "reviewer": reviewer,
        "qa_supervisor": actors["qa_supervisor"],
        "regulatory_manager": actors["regulatory_manager"],
        "qa_approver": actors["qa_approver"],
    }


def _acts_on_behalf(user):
    """True when ``user`` may act for another role-holder.

    Two accounts can: a holder of the delegated-approval role, and
    Administrator — the long-standing escape hatch, which is the same
    situation and is now recorded the same way rather than silently."""
    if not user:
        return False
    if user == "Administrator":
        return True
    return PROXY_ROLE in frappe.get_roles(user)


@frappe.whitelist(methods=["POST"])
def set_return_reason(docname, reason):
    """Store the reason for a Return action the caller is about to apply.

    The form calls this from before_workflow_action. It has to be its own
    request: apply_workflow reloads the document from the database, so a
    reason typed into the form beforehand would never reach the save."""
    doc = frappe.get_doc("GMP Document", docname)
    doc.check_permission("read")

    reason = cstr(reason).strip()
    if not reason:
        frappe.throw(_("Enter the reason for returning the document."))
    if doc.docstatus != 0:
        frappe.throw(_("{0} is no longer in review.").format(docname))

    user = frappe.session.user
    actor_field = _STATE_WRITE_ACTOR.get(doc.workflow_status)
    if not (_is_unrestricted(user) or (actor_field and doc.get(actor_field) == user)):
        frappe.throw(
            _("Only the approver {0} is waiting on can return it.").format(docname),
            frappe.PermissionError,
        )

    doc.db_set("last_revision_request", reason, update_modified=False)


@frappe.whitelist()
def get_my_pending_count(user=None):
    """Used by the workspace pending-count badge: how many documents are
    waiting on this user at each stage of the chain, including the QA queue
    (counted only when the user is the row currently awaiting review).

    Someone else's workload is visible only to the unrestricted roles."""
    if user and user != frappe.session.user and not _is_unrestricted(frappe.session.user):
        frappe.throw(_("You can only see your own pending documents."), frappe.PermissionError)
    user = user or frappe.session.user
    stage_actor = (
        ("supervisor_approval", WF_PENDING_SUPERVISOR, "supervisor"),
        ("to_review", WF_UNDER_REVIEW, "reviewer"),
        ("qa_supervisor", WF_PENDING_QA_SUPERVISOR, "qa_supervisor"),
        ("regulatory", WF_PENDING_REGULATORY, "regulatory_manager"),
        ("manager_approval", WF_PENDING_MANAGER, "reviewer"),
        ("to_approve", WF_PENDING_FINAL_QA, "qa_approver"),
        ("to_revise", WF_REVISION, "prepared_by"),
    )
    counts = {}
    for key, state, actor_field in stage_actor:
        counts[key] = frappe.db.count("GMP Document", filters={
            "docstatus": 0, "workflow_status": state, actor_field: user,
        })
    counts["qa_queue"] = frappe.db.count("GMP QA Review", filters={
        "parenttype": "GMP Document", "reviewer": user, "status": QA_AWAITING,
    })
    counts["total"] = sum(counts.values())
    return counts


@frappe.whitelist()
def get_approval_progress(docname):
    """The approval chain of one document — who did what and when, and who it
    is waiting on now — for the progress bar at the top of its form."""
    doc = frappe.get_doc("GMP Document", docname)
    doc.check_permission("read")
    return doc._approval_progress()


def _create_todo(doc, allocated_to, description):
    if not allocated_to:
        return
    frappe.get_doc({
        "doctype": "ToDo",
        "allocated_to": allocated_to,
        "reference_type": doc.doctype,
        "reference_name": doc.name,
        "description": description,
        "status": "Open",
        "priority": "Medium",
    }).insert(ignore_permissions=True)


def _close_open_todos(doc, allocated_to):
    if not allocated_to:
        return
    open_todos = frappe.get_all(
        "ToDo",
        filters={
            "reference_type": doc.doctype,
            "reference_name": doc.name,
            "allocated_to": allocated_to,
            "status": "Open",
        },
        pluck="name",
    )
    for t in open_todos:
        frappe.db.set_value("ToDo", t, "status", "Closed")


def _assign_queue_reviewer(doc, user, description):
    """Native assignment (updates `_assign` + creates the ToDo) so the queued
    reviewer sees the document under 'Assigned to me'. Falls back to a plain
    ToDo if the assignment API refuses (e.g. the user already holds one)."""
    from frappe.desk.form.assign_to import add as assign_add

    try:
        assign_add(
            {
                "assign_to": [user],
                "doctype": doc.doctype,
                "name": doc.name,
                "description": description,
            },
            ignore_permissions=True,
        )
    except Exception:
        _create_todo(doc, user, description)


def _unassign_queue_reviewer(doc, user):
    """Mirror of _assign_queue_reviewer: clears `_assign` and the ToDo."""
    from frappe.desk.form.assign_to import remove as assign_remove

    if not user:
        return
    try:
        assign_remove(doc.doctype, doc.name, user, ignore_permissions=True)
    except Exception:
        pass
    _close_open_todos(doc, allocated_to=user)


def _get_doc_for_qa_action(docname, expected_state):
    doc = frappe.get_doc("GMP Document", docname)
    if doc.workflow_status != expected_state:
        frappe.throw(
            _("This action requires the document to be in state {0} (it is {1}).").format(
                frappe.bold(_(expected_state)), frappe.bold(_(doc.workflow_status))
            )
        )
    return doc


def _require_qa_supervisor(doc):
    user = frappe.session.user
    if (
        user == doc.qa_supervisor
        or user == "Administrator"
        or {"DMS Manager", "System Manager"} & set(frappe.get_roles(user))
    ):
        return
    frappe.throw(
        _("Only the QA Supervisor assigned to this document may perform this action."),
        frappe.PermissionError,
    )


@frappe.whitelist()
def delegate_qa_review(docname, reviewers):
    """QA Supervisor hands the document to a SEQUENTIAL queue of reviewers.

    ``reviewers`` is an ordered list of User ids (JSON string or list); order
    is the review order. Only the first reviewer receives the task; each
    completion hands it to the next. The document leaves 'Pending QA
    Supervisor' for 'QA Review In Progress' and only proceeds to the Manager
    once every queued reviewer has completed (or been skipped with reason —
    at least one real approval is required)."""
    doc = _get_doc_for_qa_action(docname, WF_PENDING_QA_SUPERVISOR)
    _require_qa_supervisor(doc)

    reviewers = frappe.parse_json(reviewers) if isinstance(reviewers, str) else reviewers
    reviewers = [r for r in (reviewers or []) if r]
    if not reviewers:
        frappe.throw(_("Select at least one reviewer to delegate to."))
    if len(reviewers) != len(set(reviewers)):
        frappe.throw(_("The same reviewer appears more than once in the queue."))

    for user in reviewers:
        if not frappe.db.get_value("User", user, "enabled"):
            frappe.throw(_("User {0} does not exist or is disabled.").format(frappe.bold(user)))
        # Separation of duties: the author must never QA-review their own
        # document.
        if user == doc.prepared_by:
            frappe.throw(_("The preparer ({0}) cannot be a QA reviewer of their own document.").format(frappe.bold(user)))

    # Retire any leftover open rows of earlier rounds, then append the new
    # round. Old rows are kept — the delegation history is audit data.
    doc._supersede_open_qa_rows()
    rnd = doc._current_qa_round() + 1
    for user in reviewers:
        doc.append("qa_reviews", {"reviewer": user, "status": QA_QUEUED, "round": rnd})
    doc.db_set("qa_review_complete", 0, update_modified=False)
    doc.save(ignore_permissions=True)

    _close_open_todos(doc, allocated_to=doc.qa_supervisor)
    doc._server_transition(
        WF_QA_IN_PROGRESS,
        _("QA Supervisor {0} delegated sequential review (round {1}) to: {2}").format(
            frappe.session.user, rnd, " → ".join(reviewers)
        ),
    )
    doc._activate_next_qa_reviewer()
    return {"round": rnd, "reviewers": reviewers}


@frappe.whitelist()
def complete_qa_review(docname, decision, comments=None):
    """The reviewer currently holding the queue head records their outcome.

    decision 'Approve' → the task passes to the next reviewer in the queue
    (or, when the queue drains, the document moves on to the Manager).
    decision 'Return' → the queue halts and the document goes back to the QA
    Supervisor; a reason is mandatory."""
    doc = _get_doc_for_qa_action(docname, WF_QA_IN_PROGRESS)
    head = doc._qa_queue_head()
    if not head:
        frappe.throw(_("No QA reviewer is currently awaiting review on this document."))
    user = frappe.session.user
    if user not in (head.reviewer, "Administrator"):
        frappe.throw(
            _("It is {0}'s turn in the review queue — only they can complete this review.").format(
                frappe.bold(head.reviewer)
            ),
            frappe.PermissionError,
        )
    if decision not in ("Approve", "Return"):
        frappe.throw(_("Decision must be Approve or Return."))
    comments = (comments or "").strip()
    if decision == "Return" and not comments:
        frappe.throw(_("A reason is mandatory when returning the document."))

    status = QA_APPROVED if decision == "Approve" else QA_RETURNED
    frappe.db.set_value(
        "GMP QA Review", head.name,
        {"status": status, "completed_on": now_datetime(), "comments": comments},
        update_modified=False,
    )
    head.status = status
    _unassign_queue_reviewer(doc, head.reviewer)
    doc.add_comment(
        "Workflow",
        _("QA review by {0}: {1}{2}").format(
            head.reviewer, _(status), " — {0}".format(comments) if comments else ""
        ),
    )

    if status == QA_RETURNED:
        doc._server_transition(
            WF_PENDING_QA_SUPERVISOR,
            _("QA reviewer {0} returned the document to the QA Supervisor").format(head.reviewer),
        )
        _create_todo(doc, doc.qa_supervisor, _("QA Supervisor — reviewer returned {0}").format(doc.name))
        return {"status": status, "next": None}

    nxt = doc._activate_next_qa_reviewer()
    if not nxt:
        doc._finish_qa_queue()
    return {"status": status, "next": nxt.reviewer if nxt else None}


@frappe.whitelist()
def skip_qa_reviewer(docname, reason):
    """QA Supervisor skips the reviewer currently holding the queue head
    (absence cover). The skip and its mandatory reason are logged; the task
    passes to the next reviewer in the queue. A round in which everyone was
    skipped returns to the QA Supervisor instead of advancing."""
    doc = _get_doc_for_qa_action(docname, WF_QA_IN_PROGRESS)
    _require_qa_supervisor(doc)
    reason = (reason or "").strip()
    if not reason:
        frappe.throw(_("A reason is mandatory when skipping a reviewer."))
    head = doc._qa_queue_head()
    if not head:
        frappe.throw(_("No QA reviewer is currently awaiting review on this document."))

    frappe.db.set_value(
        "GMP QA Review", head.name,
        {"status": QA_SKIPPED, "completed_on": now_datetime(), "skip_reason": reason},
        update_modified=False,
    )
    head.status = QA_SKIPPED
    _unassign_queue_reviewer(doc, head.reviewer)
    doc.add_comment(
        "Workflow",
        _("QA reviewer {0} skipped by {1}: {2}").format(head.reviewer, frappe.session.user, reason),
    )

    nxt = doc._activate_next_qa_reviewer()
    if not nxt:
        doc._finish_qa_queue()
    return {"skipped": head.reviewer, "next": nxt.reviewer if nxt else None}
