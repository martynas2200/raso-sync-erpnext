frappe.ui.form.on("Employee", {
    refresh(frm) {
        if (frm.is_new()) return;

        frm.add_custom_button(__("Pass to RASO"), () => open_raso_user_dialog(frm));
    },
});

function get_random_password(length = 4) {
    return Array.from(crypto.getRandomValues(new Uint8Array(length)), (byte) => byte % 10).join(
        ""
    );
}

function get_utf8_length(value) {
    return new TextEncoder().encode(value || "").length;
}

function get_default_surname(frm) {
    if (frm.doc.last_name) return frm.doc.last_name;

    const first = frm.doc.first_name || "";
    const full = frm.doc.employee_name || "";
    if (first && full.startsWith(first)) return full.slice(first.length).trim();
    return "";
}

function open_raso_user_dialog(frm) {
    // True once we know this employee already has a RASO code: the send replaces its password.
    let is_update = false;

    const warning = `
		<div class="alert alert-warning" style="margin-bottom: 12px;">
			<ul>
				<li>${__(
                    "This sends one user row to the RASO POS server and creates a POS login. If a RASO user already exists with the same code, its name, password and group are overwritten."
                )}
                </li>
				<li>${__(
                    "ERPNext cannot see RASO codes, so this is not fully checked for you. Only employee mapping in doctype of `RASO Sync Settings` are checked, and they might not be always be up to date."
                )}</li>
				<li>${__("The password is sent once, and never saved on ERPNext.")}</li>
			</ul>
		</div>`;

    const dialog = new frappe.ui.Dialog({
        title: __("Pass {0} to RASO", [frm.doc.employee_name || frm.doc.name]),
        size: "large",
        fields: [
            { fieldname: "warning_html", fieldtype: "HTML", options: warning },
            {
                fieldname: "code",
                fieldtype: "Data",
                label: __("RASO user code"),
                reqd: 1,
                description: __("An integer that does not exist in RASO yet."),
                onchange() {
                    const code = dialog.get_value("code");
                    if (!code) return;

                    frappe.call({
                        method: "raso_sync.api.pos_users.check_raso_mapping",
                        args: { employee: frm.doc.name, code },
                        callback(r) {
                            const data = r.message || {};
                            const owner = data.code_owner;
                            if (data.code_status !== "taken" || !owner) return;

                            frappe.msgprint({
                                title: __("Code already used"),
                                indicator: "red",
                                message: __(
                                    "RASO code {0} is already mapped to {1}. Sending it would overwrite that POS user.",
                                    [owner.raso_user_code, owner.sales_person]
                                ),
                            });
                        },
                    });
                },
            },
            { fieldtype: "Column Break" },
            {
                fieldname: "group_code",
                fieldtype: "Data",
                label: __("Group code"),
                default: "D1",
                reqd: 1,
                description: __(
                    "Default groups: <code>A1</code> (Administrators) and <code>D1</code> (Employees). The group decides the POS rights."
                ),
            },
            {
                fieldname: "sales_person",
                fieldtype: "Link",
                options: "Sales Person",
                label: __("Sales Person"),
                description: __("Leave empty to create one for this employee."),
            },
            {
                fieldtype: "Section Break",
                label: __("Name in RASO"),
            },
            {
                fieldname: "first_name",
                fieldtype: "Data",
                label: __("Name"),
                reqd: 1,
                default: frm.doc.first_name || "",
            },
            { fieldtype: "Column Break" },
            {
                fieldname: "last_name",
                fieldtype: "Data",
                label: __("Surname"),
                reqd: 1,
                default: get_default_surname(frm),
            },
            { fieldtype: "Section Break", label: __("POS password") },
            {
                fieldname: "password",
                fieldtype: "Data",
                label: __("Password"),
                reqd: 1,
                description: __(
                    "Digits only, as typed on the POS numpad. Shown in plain text so it can be handed over; it is not stored anywhere."
                ),
            },
            {
                fieldname: "generate_password",
                fieldtype: "Button",
                label: __("Generate"),
                click: () => dialog.set_value("password", get_random_password()),
            },
            { fieldtype: "Section Break" },
            {
                fieldname: "acknowledge",
                fieldtype: "Check",
                label: __(
                    "I understand an existing RASO user with this code will be overwritten if it exists."
                ),
            },
        ],
        primary_action_label: __("Send to RASO"),
        primary_action(values) {
            if (!values.acknowledge) {
                frappe.msgprint(__("Tick the acknowledgement before sending."));
                return;
            }

            const code = (values.code || "").trim();
            if (!/^[1-9]\d*$/.test(code)) {
                frappe.msgprint(__("RASO user code must be a positive integer."));
                return;
            }

            if (!values.password) {
                frappe.msgprint(__("A POS password is required."));
                return;
            }

            const password_bytes = get_utf8_length(values.password);
            if (password_bytes > 31) {
                frappe.msgprint(
                    __(
                        "This password is too long for RASO. Use digits only as the POS keypad has no letters."
                    )
                );
                return;
            }

            if (!(values.first_name || "").trim() || !(values.last_name || "").trim()) {
                frappe.msgprint(__("Name and Surname are both required."));
                return;
            }

            frappe.call({
                method: "raso_sync.api.pos_users.pass_employee_to_raso",
                type: "POST",
                args: {
                    employee: frm.doc.name,
                    code,
                    password: values.password,
                    group_code: values.group_code,
                    sales_person: values.sales_person || null,
                    first_name: values.first_name,
                    last_name: values.last_name,
                },
                freeze: true,
                freeze_message: __("Sending to RASO..."),
                callback(r) {
                    if (r.exc) return;

                    dialog.hide();
                    frappe.show_alert({
                        message: is_update
                            ? __("RASO user {0} updated — its POS password was changed.", [
                                  r.message.raso_user_code,
                              ])
                            : __(
                                  "RASO user {0} sent. It appears in the POS after the next RASO import run.",
                                  [r.message.raso_user_code]
                              ),
                        indicator: "green",
                    });
                    frm.reload_doc();
                },
            });
        },
    });

    dialog.show();

    frappe.call({
        method: "raso_sync.api.pos_users.check_raso_mapping",
        args: { employee: frm.doc.name },
        callback(r) {
            const data = r.message || {};

            if (data.already_provisioned) {
                is_update = true;

                const existing_code = data.already_provisioned.raso_user_code;

                dialog.set_title(
                    __("{0} is RASO code {1} | POS Password Change", [
                        frm.doc.employee_name || frm.doc.name,
                        existing_code,
                    ])
                );
                dialog.set_value("code", existing_code);
                dialog.set_value("sales_person", data.already_provisioned.sales_person);
                dialog.set_df_property("code", "read_only", 1);
                dialog.set_df_property("sales_person", "read_only", 1);
                dialog.set_df_property(
                    "password",
                    "label",
                    __("New POS password (replaces the current one)")
                );
                dialog.set_df_property(
                    "password",
                    "description",
                    __(
                        "This becomes the password of RASO user {0}. The password used at the POS now stops working after the next RASO import run.",
                        [existing_code]
                    )
                );
                dialog.set_df_property(
                    "acknowledge",
                    "label",
                    __(
                        "I understand RASO user {0} already exists: this overwrites its name, group and POS password",
                        [existing_code]
                    )
                );
                dialog.set_df_property(
                    "warning_html",
                    "options",
                    `<div class="alert alert-warning" style="margin-bottom: 12px;"><b>${__(
                        "You are changing the POS password"
                    )}</b><br>${__(
                        "RASO user {0} already exists. Sending again replaces its name, group and password",
                        [existing_code]
                    )}</div>`
                );
                dialog.set_primary_action(
                    __("Update RASO user and change password"),
                    dialog.primary_action
                );
            } else if (data.sales_person) {
                dialog.set_value("sales_person", data.sales_person);
            }
        },
    });
}
