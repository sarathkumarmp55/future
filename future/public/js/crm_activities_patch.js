// Lead / Opportunity > Activities: Frappe lets only a task's allocated person, assigner or creator
// close it, but the tab shows a "Mark as closed" box on every open task, so ticking someone else's
// ends in "Not permitted". Show the box only on tasks the user may close (asked from the server).
(() => {
    const Activities = window.erpnext && erpnext.utils && erpnext.utils.CRMActivities;
    if (!Activities || Activities.prototype.__future_closable) return;
    Activities.prototype.__future_closable = true;

    const _create_task = Activities.prototype.create_task;
    Activities.prototype.create_task = function () {
        // ERPNext calls this right after it renders the open tasks
        _create_task.call(this);
        const $boxes = $(this.open_activities_wrapper).find(".open-tasks .completion-checkbox");
        const names = $boxes.map((_, el) => $(el).attr("name")).get();
        if (!names.length) return;
        $boxes.closest(".checkbox").hide();
        frappe
            .xcall("future.lead_management.closable_todos", { names })
            .then((closable) => {
                const allowed = new Set(closable || []);
                $boxes.each((_, el) => {
                    if (allowed.has($(el).attr("name"))) {
                        $(el).closest(".checkbox").show();
                    }
                });
            });
    };
})();
