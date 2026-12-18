// HR Addons Dashboard: what is waiting on HR across the Future HR doctypes.
// Same quiet look as the Hostel Dashboard (FutureDash); lists sit in panels collapsed by default.
frappe.pages["hr-addons-dashboard"].on_page_load = function (wrapper) {
	const page = frappe.ui.make_app_page({ parent: wrapper, title: __("HR Addons Dashboard"), single_column: true });
	frappe.require("/assets/future/js/future_dash.js", () => {
		wrapper.hr_addons_dashboard = new HrAddonsDashboard(page);
	});
};

frappe.pages["hr-addons-dashboard"].on_page_show = function (wrapper) {
	wrapper.hr_addons_dashboard && wrapper.hr_addons_dashboard.refresh();
};

// card order on the page; a key the server left out (no read permission) is skipped
const HRA_CARDS = [
	"profile_requests",
	"resignations",
	"tenure_reviews",
	"policy_acknowledgements",
	"appraisals",
	"social_posts",
	"job_requisitions",
	"salary_access",
];

const HRA_NOTES = {
	profile_requests: __("waiting for a decision"),
	resignations: __("not yet relieved"),
	tenure_reviews: __("open or with HR"),
	policy_acknowledgements: __("employee-policy pairs"),
	appraisals: __("self or appraiser submitted"),
	social_posts: __("Future Connect feed"),
	job_requisitions: __("not filled or closed"),
	salary_access: __("salary privacy log"),
};

class HrAddonsDashboard {
	constructor(page) {
		this.page = page;
		FutureDash.styles();
		this.styles();
		page.add_inner_button(__("Workspace"), () => frappe.set_route("hr-addons"));
		page.add_inner_button(__("Refresh"), () => this.refresh());
		this.$root = $(`<div class="fd-root hra-root"></div>`).appendTo(page.main);
		this.refresh();
	}

	styles() {
		if (document.getElementById("hra-styles")) return;
		const el = document.createElement("style");
		el.id = "hra-styles";
		el.textContent = `
.hra-root .hra-strip { grid-template-columns: repeat(4, minmax(0, 1fr)); }
.hra-root .hra-strip .fd-fig:nth-child(4n+1) { border-left: 0; }
.hra-root .hra-strip .fd-fig:nth-child(n+5) { border-top: 1px solid var(--border-color); }
.hra-root .hra-strip .fd-fig.zero .fd-fig-value { color: var(--text-muted); }
.hra-root details.fd-card { padding: 0; }
.hra-root details.fd-card > summary { list-style: none; cursor: pointer; display: flex; justify-content: space-between;
	align-items: baseline; gap: 8px; padding: 16px 24px; }
.hra-root details.fd-card > summary::-webkit-details-marker { display: none; }
.hra-root details.fd-card > summary h5 { margin: 0; font-size: 15px; font-weight: 600; color: var(--heading-color, var(--text-color)); }
.hra-root details.fd-card > summary .hra-chev { color: var(--text-muted); transition: transform .15s ease; }
.hra-root details.fd-card[open] > summary .hra-chev { transform: rotate(90deg); }
.hra-root details.fd-card > .hra-body { padding: 0 24px 16px; }
@media (max-width: 1000px) { .hra-root .hra-strip { grid-template-columns: 1fr 1fr !important; }
	.hra-root .hra-strip .fd-fig { border-left: 0; } .hra-root .hra-strip .fd-fig:nth-child(even) { border-left: 1px solid var(--border-color); }
	.hra-root .hra-strip .fd-fig:nth-child(n+3) { border-top: 1px solid var(--border-color); } }
`;
		document.head.appendChild(el);
	}

	refresh() {
		this.$root.addClass("fd-loading");
		frappe
			.xcall("future.future_hr_addons.api.get_dashboard")
			.then((d) => this.render(d))
			.finally(() => this.$root.removeClass("fd-loading"));
	}

	open_list(doctype, filters) {
		frappe.route_options = Object.assign({}, filters || {});
		frappe.set_route("List", doctype);
	}

	panel(key, title, count, body) {
		return `<details class="fd-card" data-panel="${key}">
			<summary><h5>${title}</h5><span class="fd-sub">${count} <span class="hra-chev">›</span></span></summary>
			<div class="hra-body">${body}</div></details>`;
	}

	render(d) {
		const D = FutureDash;
		const counts = d.counts || {};
		const keys = HRA_CARDS.filter((k) => counts[k]);

		const figs = keys.map((k) => {
			const c = counts[k];
			return D.fig(D.esc(c.label), D.int(c.count), HRA_NOTES[k] || "", c.count ? "" : "zero", `data-card="${k}"`);
		});
		const strip = figs.length
			? `<section class="fd-strip hra-strip">${figs.join("")}</section>`
			: D.empty(__("You cannot read any of the HR Addons records."));

		const waiting = d.waiting || [];
		const waiting_body = waiting.length
			? `<table class="fd-table"><thead><tr><th>${__("Record")}</th><th>${__("Type")}</th><th>${__("Status")}</th>
				<th class="num">${__("Updated")}</th></tr></thead><tbody>
				${waiting.map((r) => `<tr class="fd-click" data-doctype="${D.esc(r.doctype)}" data-name="${D.esc(r.name)}">
					<td>${D.esc(r.title)}<div class="fd-sub">${D.esc(r.name)}</div></td><td>${D.esc(__(r.doctype))}</td>
					<td>${D.pill(__(r.status))}</td><td class="num">${D.date((r.modified || "").slice(0, 10))}</td></tr>`).join("")}
				</tbody></table>`
			: D.empty(__("Nothing is waiting on HR."));

		let tenure = "";
		if (d.tenure_due) {
			const rows = d.tenure_due;
			const body = rows.length
				? `<table class="fd-table"><thead><tr><th>${__("Employee")}</th><th>${__("Review")}</th><th>${__("Status")}</th>
					<th class="num">${__("Due on")}</th></tr></thead><tbody>
					${rows.map((r) => {
						const late = r.due_on && r.due_on < d.today;
						return `<tr class="fd-click" data-doctype="Tenure Review" data-name="${D.esc(r.name)}">
						<td>${D.esc(r.employee_name || r.name)}</td><td>${D.esc(__(r.review_type || ""))}</td>
						<td>${D.pill(__(r.status))}</td><td class="num">${late ? D.pill(D.date(r.due_on), "warn") : D.date(r.due_on)}</td></tr>`;
					}).join("")}</tbody></table>`
				: D.empty(__("No tenure review is open."));
			tenure = this.panel("tenure", __("Tenure reviews due"), rows.length, body);
		}

		// keep a panel the user opened open across refreshes; all start collapsed
		const opened = new Set(this.$root.find("details[open]").map((i, el) => el.dataset.panel).get());
		this.$root.html(`
			${strip}
			<div class="fd-grid" style="grid-template-columns: minmax(0,1.4fr) minmax(0,1fr)">
				${this.panel("waiting", __("Latest pending items"), waiting.length, waiting_body)}
				${tenure}
			</div>`);

		opened.forEach((k) => this.$root.find(`details[data-panel="${k}"]`).attr("open", ""));
		this.$root.find("[data-card]").on("click", (e) => {
			const c = counts[$(e.currentTarget).attr("data-card")];
			c && this.open_list(c.doctype, c.filters);
		});
		this.$root.find("tr[data-doctype]").on("click", (e) => {
			const $r = $(e.currentTarget);
			frappe.set_route("Form", $r.attr("data-doctype"), $r.attr("data-name"));
		});
	}
}
