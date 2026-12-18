// Travel policy on the Travel Request form (future/hr/travel/request.py). While the policy is on the trip,
// estimate / advance and approval sections show; it is approved with the Approve button (level n of m,
// public/js/connect_chain.js), which submits it on the last level. With the policy off they stay hidden
// and the form is stock HRMS (a request already on its approval levels still shows them).
frappe.provide("future.travel_request");

future.travel_request.SECTIONS = [
	"custom_trip_section",
	"custom_advance_section",
	"custom_approval_section",
];

future.travel_request.show = function (frm, on) {
	const routed = on || cint(frm.doc.custom_approval_level) > 0 || !!frm.doc.custom_approval_status;
	future.travel_request.SECTIONS.forEach((f) => frm.toggle_display(f, routed));
};

if (!future.travel_request.registered) {
	future.travel_request.registered = true;
	frappe.ui.form.on("Travel Request", {
		refresh(frm) {
			const onload = frm.doc.__onload || {};
			if (!frm.is_new()) {
				future.travel_request.show(frm, !!onload.travel_policy_enabled);
				return;
			}
			frappe
				.call({ method: "future.hr.travel.request.policy_enabled", type: "GET" })
				.then((r) => future.travel_request.show(frm, !!r.message));
		},
	});
}
