import { Component, onWillStart } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { View } from "@web/views/view";

class Institution extends Component {
    static template = "gt_college_university.Institution";
    static components = { View };

    setup() {
        const orm = useService("orm");
        onWillStart(async () => {
            this.institution = await orm.call("res.company", "get_college_institution_view", []);
        });
    }
}

registry.category("actions").add("gt_college_university.institution", Institution);
