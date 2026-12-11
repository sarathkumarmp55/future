// Salary privacy (see future/hr/salary_privacy.py). Salary Viewers are asked for their 6-digit PIN
// when they open a protected document or report; the server refuses the data until they unlock.
frappe.provide("future.salary_privacy");

(() => {
	const sp = future.salary_privacy;
	const API = "future.hr.salary_privacy.";
	let relock_timer = null;

	sp.state = () => frappe.boot.salary_privacy || {};
	sp.refresh = () =>
		frappe.xcall(API + "status").then((status) => {
			frappe.boot.salary_privacy = status;
			return status;
		});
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

	const pin_field = (fieldname, label) => ({ fieldname, label, fieldtype: "Password", reqd: 1 });
	const note = (text) => ({ fieldtype: "HTML", options: `<p class="text-muted small">${text}</p>` });

	// mode: "set" (first PIN), "unlock", "expired", "change", "reset" (from the emailed link)
	sp.prompt = (mode, on_done, token) => {
		const s = sp.state();
		if (sp.dialog) return;
		const new_pin = [pin_field("pin", __("New PIN")), pin_field("confirm", __("Repeat new PIN"))];
		const modes = {
			set: {
				title: __("Set your salary PIN"),
				fields: [note(__("Choose a 6-digit PIN only you know. You will type it when you open salary figures.")), ...new_pin],
				method: "set_pin",
				button: __("Save PIN"),
			},
			unlock: {
				title: __("Unlock salary figures"),
				fields: [
					note(
						s.extend_while_active
							? __("Stays unlocked while you work; locks after {0} minutes without salary activity.", [s.unlock_minutes || 15])
							: __("Salary figures stay unlocked for {0} minutes.", [s.unlock_minutes || 15])
					),
					pin_field("pin", __("PIN")),
					...(s.allow_email_reset
						? [{ fieldtype: "HTML", fieldname: "forgot", options: `<a href="#" class="small salary-pin-forgot">${__("Forgot PIN?")}</a>` }]
						: []),
				],
				method: "unlock",
				button: __("Unlock"),
			},
			expired: {
				title: __("Your salary PIN has expired"),
				fields: [note(__("Choose a new PIN. It must be different from the old one.")), pin_field("current_pin", __("Current PIN")), ...new_pin],
				method: "set_pin",
				button: __("Change PIN"),
			},
			change: {
				title: __("Change salary PIN"),
				fields: [pin_field("current_pin", __("Current PIN")), ...new_pin],
				method: "set_pin",
				button: __("Change PIN"),
			},
			reset: {
				title: __("Reset salary PIN"),
				fields: [
					...(s.reset_requires_password ? [{ fieldname: "password", label: __("Your login password"), fieldtype: "Password", reqd: 1 }] : []),
					...new_pin,
				],
				method: "reset_pin_with_token",
				button: __("Save new PIN"),
			},
		};
		const m = modes[mode];
		const d = new frappe.ui.Dialog({
			title: m.title,
			fields: m.fields,
			primary_action_label: m.button,
			primary_action(values) {
				if (values.confirm !== undefined && values.pin !== values.confirm) {
					frappe.msgprint(__("The two new PINs do not match."));
					return;
				}
				const args = { pin: values.pin };
				if (values.current_pin) args.current_pin = values.current_pin;
				if (mode === "reset") Object.assign(args, { token, password: values.password });
				frappe.call({ method: API + m.method, args, freeze: true }).then(({ message: res }) => {
					frappe.boot.salary_privacy = res.status;
					if (!res.ok) {
						d.fields_dict.pin && d.set_value("pin", "");
						frappe.msgprint({ message: res.message, indicator: "red" });
						if (mode === "set" && res.status.pin_set) {
							d.hide();
							setTimeout(() => sp.prompt("unlock", on_done), 300);
							return;
						}
						if (mode === "unlock" && res.status.pin_expired) {
							d.hide();
							setTimeout(() => sp.prompt("expired", on_done), 300);
						}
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
		// "one-time-code": Chrome ignores "off" and would offer the saved login password in the PIN box.
		d.$wrapper
			.find("input[type=password]")
			.not("[data-fieldname=password]")
			.attr({ inputmode: "numeric", maxlength: 6, autocomplete: "one-time-code" });
		d.$wrapper.find(".salary-pin-forgot").on("click", (e) => {
			e.preventDefault();
			frappe.confirm(__("Email a PIN reset link to your own email address?"), () =>
				frappe.call({ method: API + "request_pin_reset", freeze: true }).then(({ message: res }) =>
					frappe.msgprint({ message: res.message, indicator: res.ok ? "green" : "red" })
				)
			);
		});
	};

	sp.lock = () =>
		frappe.call({ method: API + "lock" }).then(({ message }) => {
			frappe.boot.salary_privacy = message;
			window.location.reload();
		});

	sp.schedule_relock = () => {
		clearTimeout(relock_timer);
		const until = sp.state().unlocked_until;
		if (!until) return;
		relock_timer = setTimeout(() => {
			// The server extends the unlock while the user keeps working; ask before locking the screen.
			frappe.xcall(API + "status").then((status) => {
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
		// frappe.boot is cached per user on the server, so ask for the current PIN state first.
		sp.refresh().then((fresh) => {
			if (sp.is_unlocked() || !is_salary_route(frappe.get_route())) return;
			const reload = () => window.location.reload();
			sp.prompt(!fresh.pin_set ? "set" : fresh.pin_expired ? "expired" : "unlock", reload);
		});
	}

	function check_reset_link() {
		const token = new URLSearchParams(window.location.search).get("salary_pin_reset");
		if (!token) return;
		const url = new URL(window.location.href);
		url.searchParams.delete("salary_pin_reset");
		window.history.replaceState(null, "", url.toString());
		sp.prompt("reset", null, token);
	}

	// Always ask the server: the cached boot may predate enabling salary privacy or setting a PIN.
	$(document).on("app_ready", () => sp.refresh().then(start));

	function start(s) {
		if (!s.enabled) return;
		(s.protected || []).forEach((doctype) =>
			frappe.ui.form.on(doctype, "refresh", (frm) => {
				if (!sp.is_unlocked()) return;
				frm.add_custom_button(__("Lock salary"), sp.lock, __("Salary PIN"));
				frm.add_custom_button(__("Change salary PIN"), () => sp.prompt("change"), __("Salary PIN"));
			})
		);
		frappe.router.on("change", check_route);
		sp.schedule_relock();
		check_reset_link();
		check_route();
	}
})();
