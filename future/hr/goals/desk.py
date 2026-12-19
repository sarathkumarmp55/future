"""Goals in Desk: the Goal form's colour, Ask details / Answer buttons (future/public/js/goal.js)."""

import frappe

from future.hr.goals import flow, policy, scoring


def set_onload(doc, method=None):
	"""What the form needs: the colour and whether the user may ask / answer."""
	user = frappe.session.user
	doc.set_onload(
		"goals",
		{
			"rag": scoring.rag(doc),
			"can_ask": policy.can_ask(user, doc),
			"can_answer": policy.can_answer(user, doc),
		},
	)


@frappe.whitelist()
def ask(name: str, question: str) -> None:
	flow.ask(name, question)


@frappe.whitelist()
def answer(name: str, answer: str) -> None:
	flow.answer(name, answer)
