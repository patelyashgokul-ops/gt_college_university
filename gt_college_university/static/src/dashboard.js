import { Component, onWillStart } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";

class CollegeDashboard extends Component {
    static template = "gt_college_university.Dashboard";

    setup() {
        this.actions = useService("action");
        const orm = useService("orm");
        onWillStart(async () => {
            this.overview = await orm.call("gt.cu.department", "college_overview", []);
        });
    }

    open(item) {
        return this.actions.doAction("gt_college_university.act_" + item.key);
    }
}

registry.category("actions").add("gt_cu_dashboard", CollegeDashboard);
