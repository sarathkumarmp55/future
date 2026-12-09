// Salary privacy (see future/hr/salary_privacy.py). Salary Viewers are asked for their 6-digit PIN
// when they open a protected document or report; the server refuses the data until they unlock.
frappe.provide("future.salary_privacy");

(() => {
	const sp = future.salary_privacy;
	let relock_timer = null;

	sp.state = () => frappe.boot.salary_privacy || {};
	sp.is_unlocked = () => {
		const until = sp.state().unlocked_until;
		return !!until && moment(until).isAfter(moment());
	};

	function is_salary_route(route) {
		const s = sp.state();
		const [view, name] = route || [];
		if (["Form", "List", "Report", "Tree"].includes(view)) return (s.protected || []).includes(name);
		if (view === "query-report") return (s.reports || []).includes(name);
		return false;
	}

	sp.prompt = (on_done) => {
		const s = sp.state();
		if (sp.dialog) return;
		const first_time = !s.pin_set;
		const pin_field = (fieldname, label) => ({ fieldname, label, fieldtype: "Password", reqd: 1 });
		const d = new frappe.ui.Dialog({
			title: first_time ? __("Set your salary PIN") : __("Unlock salary figures"),
			fields: [
				{
					fieldtype: "HTML",
					options: `<p class="text-muted small">${
						first_time
							? __("Choose a 6-digit PIN only you know. You will type it each time you open salary figures.")
							: __("Salary figures stay unlocked for {0} minutes.", [s.unlock_minutes || 15])
					}</p>`,
				},
				pin_field("pin", first_time ? __("New PIN") : __("PIN")),
				...(first_time ? [pin_field("confirm", __("Repeat PIN"))] : []),
			],
			primary_action_label: first_time ? __("Save PIN") : __("Unlock"),
			primary_action(values) {
				if (first_time && values.pin !== values.confirm) {
					frappe.msgprint(__("The two PINs do not match."));
					return;
				}
				frappe
					.call({
						method: first_time ? "future.hr.salary_privacy.set_pin" : "future.hr.salary_privacy.unlock",
						args: { pin: values.pin },
						freeze: true,
					})
					.then(({ message: res }) => {
						frappe.boot.salary_privacy = res.status;
						if (!res.ok) {
							d.set_value("pin", "");
							frappe.msgprint({ message: res.message, indicator: "red" });
							return;
						}
						d.hide();
						frappe.show_alert({ message: res.message, indicator: "green" });
						sp.schedule_relock();
						on_done && on_done();
					});
			},
		});
		d.onhide = () => (sp.dialog = null);
		sp.dialog = d;
		d.show();
		d.$wrapper.find("input[type=password]").attr({ inputmode: "numeric", maxlength: 6, autocomplete: "off" });
	};

	sp.lock = () =>
		frappe.call({ method: "future.hr.salary_privacy.lock" }).then(({ message }) => {
			frappe.boot.salary_privacy = message;
			window.location.reload();
		});

	sp.schedule_relock = () => {
		clearTimeout(relock_timer);
		const until = sp.state().unlocked_until;
		if (!until) return;
		relock_timer = setTimeout(() => {
			// The server extends the unlock while the user keeps working; ask before locking the screen.
			frappe.xcall("future.hr.salary_privacy.status").then((status) => {
				frappe.boot.salary_privacy = status;
				if (sp.is_unlocked()) return sp.schedule_relock();
				frappe.show_alert({ message: __("Salary figures locked again."), indicator: "orange" });
				if (is_salary_route(frappe.get_route())) window.location.reload();
			});
		}, Math.max(moment(until).diff(moment()), 0) + 1000);
	};

	function check_route() {
		const s = sp.state();
		if (!s.enabled || !s.is_viewer || !is_salary_route(frappe.get_route()) || sp.is_unlocked()) return;
		if (!s.approved) {
			frappe.show_alert({
				message: __("Salary figures are hidden. Ask an existing Salary Viewer to approve you."),
				indicator: "orange",
			});
			return;
		}
		sp.prompt(() => window.location.reload());
	}

	$(document).on("app_ready", () => {
		const s = sp.state();
		if (!s.enabled) return;
		(s.protected || []).forEach((doctype) =>
			frappe.ui.form.on(doctype, "refresh", (frm) => {
				if (sp.is_unlocked()) frm.add_custom_button(__("Lock salary"), sp.lock);
			})
		);
		frappe.router.on("change", check_route);
		sp.schedule_relock();
		check_route();
	});
})();
