import json
import os
import re
import uuid

import frappe
import requests
from frappe import _
from frappe.utils import add_days, flt, getdate, now_datetime, nowdate
from frappe.utils.pdf import get_pdf

# -------------------------------------------------------------------------
# Google Drive helpers used by international overdue reminder PDFs
# -------------------------------------------------------------------------

def get_drive_session():
    connected_app_name = frappe.conf.get("google_drive_connected_app")
    authorized_user = frappe.conf.get("google_drive_authorized_user")

    if not connected_app_name or not authorized_user:
        frappe.throw(
            _("Configure google_drive_connected_app and "
              "google_drive_authorized_user in site_config.json.")
        )

    app = frappe.get_doc("Connected App", connected_app_name)
    session = app.get_oauth2_session(user=authorized_user)

    if not session:
        frappe.throw(
            _("Authorize the Google Drive Connected App as the integration user.")
        )

    return session


def drive_request(session, method, url, **kwargs):
    try:
        response = session.request(method, url, timeout=120, **kwargs)
        response.raise_for_status()
        return response.json()
    except requests.RequestException:
        frappe.log_error(
            title="Google Drive API Error",
            message=frappe.get_traceback(),
        )
        frappe.throw(_("Google Drive request failed. Check Error Log."))


def escape_drive_query(value):
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def find_or_create_folder(session, folder_name, parent_id):
    url = "https://www.googleapis.com/drive/v3/files"
    safe_name = escape_drive_query(folder_name)
    safe_parent_id = escape_drive_query(parent_id)

    result = drive_request(
        session,
        "GET",
        url,
        params={
            "q": (
                f"name = '{safe_name}' "
                "and mimeType = 'application/vnd.google-apps.folder' "
                "and trashed = false "
                f"and '{safe_parent_id}' in parents"
            ),
            "fields": "files(id,name)",
            "pageSize": 100,
        },
    )

    if result.get("files"):
        return result["files"][0]["id"]

    folder = drive_request(
        session,
        "POST",
        url,
        json={
            "name": folder_name,
            "mimeType": "application/vnd.google-apps.folder",
            "parents": [parent_id],
        },
        params={"fields": "id,name"},
    )
    return folder["id"]


def get_customer_payment_reminder_folder_id(session, customer):
    """
    Return customer folder ID:

    ERPNext_Linkfiles /
        ERPNext_Accounts /
            Customer Payment Reminders /
                Customer Name
    """

    root_id = find_or_create_folder(
        session,
        "ERPNext_Linkfiles",
        "root"
    )

    accounts_id = find_or_create_folder(
        session,
        "ERPNext_Accounts",
        root_id
    )

    reminders_id = find_or_create_folder(
        session,
        "Customer Payment Reminders",
        accounts_id
    )

    customer_folder_id = find_or_create_folder(
        session,
        customer,
        reminders_id
    )

    return customer_folder_id


def get_next_filename(session, folder_id, base_name, extension):
    """Return a unique filename; never overwrite an existing Drive file."""
    url = "https://www.googleapis.com/drive/v3/files"
    names = set()
    page_token = None

    while True:
        params = {
            "q": (
                f"'{escape_drive_query(folder_id)}' in parents "
                "and trashed = false "
                f"and name contains '{escape_drive_query(base_name)}'"
            ),
            "fields": "files(id,name),nextPageToken",
            "pageSize": 1000,
        }
        if page_token:
            params["pageToken"] = page_token

        result = drive_request(session, "GET", url, params=params)
        names.update(item["name"] for item in result.get("files", []))
        page_token = result.get("nextPageToken")
        if not page_token:
            break

    candidate = f"{base_name}{extension}"
    if candidate not in names:
        return candidate

    version = 2
    while True:
        candidate = f"{base_name}_{version}{extension}"
        if candidate not in names:
            return candidate
        version += 1


def upload_bytes(session, folder_id, base_name, content, mime_type):
    """Upload bytes to Google Drive without replacing previous files."""
    extension = os.path.splitext(base_name)[1]
    stem = base_name[:-len(extension)] if extension else base_name
    filename = get_next_filename(session, folder_id, stem, extension)

    boundary = f"frappe_drive_{uuid.uuid4().hex}"
    metadata = json.dumps({
        "name": filename,
        "parents": [folder_id],
    }).encode("utf-8")

    body = (  # noqa: UP012
        f"--{boundary}\r\n"
        "Content-Type: application/json; charset=UTF-8\r\n\r\n"
    ).encode("utf-8")
    body += metadata
    body += (  # noqa: UP012
        f"\r\n--{boundary}\r\n"
        f"Content-Type: {mime_type}\r\n\r\n"
    ).encode("utf-8")
    body += content
    body += f"\r\n--{boundary}--".encode("utf-8")  # noqa: UP012

    try:
        response = session.post(
            "https://www.googleapis.com/upload/drive/v3/files",
            params={
                "uploadType": "multipart",
                "fields": "id,name,webViewLink,mimeType",
            },
            headers={
                "Content-Type": f"multipart/related; boundary={boundary}",
            },
            data=body,
            timeout=120,
        )
        response.raise_for_status()
        uploaded = response.json()
    except requests.RequestException:
        frappe.log_error(
            title="Google Drive Upload Error",
            message=frappe.get_traceback(),
        )
        frappe.throw(_("Unable to upload {0} to Google Drive.").format(filename))

    if not uploaded.get("webViewLink"):
        frappe.throw(
            _("Google Drive did not return a view URL for {0}.").format(filename)
        )

    return uploaded


def attach_drive_file(invoice, uploaded):
    """Attach the Google Drive URL to the Sales Invoice as a File record."""
    existing = frappe.db.exists(
        "File",
        {
            "file_url": uploaded["webViewLink"],
            "attached_to_doctype": "Sales Invoice",
            "attached_to_name": invoice.name,
        },
    )
    if existing:
        return frappe.get_doc("File", existing)

    attachment = frappe.get_doc({
        "doctype": "File",
        "file_name": uploaded["name"],
        "file_url": uploaded["webViewLink"],
        "is_private": 0,
        "attached_to_doctype": "Sales Invoice",
        "attached_to_name": invoice.name,
    })
    attachment.insert(ignore_permissions=True)
    return attachment


def get_next_international_reminder_count(invoice):
    session = get_drive_session()

    customer_folder_id = get_customer_payment_reminder_folder_id(
        session,
        invoice.customer
    )

    url = "https://www.googleapis.com/drive/v3/files"
    page_token = None
    highest_count = 0
    invoice_prefix = f"{invoice.name}_"

    while True:
        params = {
            "q": (
                f"'{escape_drive_query(customer_folder_id)}' in parents "
                "and trashed = false "
                "and mimeType != 'application/vnd.google-apps.folder'"
            ),
            "fields": "files(id,name),nextPageToken",
            "pageSize": 1000,
        }

        if page_token:
            params["pageToken"] = page_token

        result = drive_request(
            session,
            "GET",
            url,
            params=params
        )

        for drive_file in result.get("files", []):
            filename = drive_file.get("name", "")

            if not filename.startswith(invoice_prefix):
                continue

            match = re.search(
                r"_(\d+)\.pdf$",
                filename,
                re.IGNORECASE
            )

            if match:
                highest_count = max(
                    highest_count,
                    int(match.group(1))
                )

        page_token = result.get("nextPageToken")

        if not page_token:
            break

    return highest_count + 1


def overdue_invoice_payment_reminder_domestic_customer():
    # every monday i want to run this function and send email to all domestic customers who have overdue invoices

    if now_datetime().weekday() == 0:  # Check if today is Monday
        try:
            sql_query = """
                SELECT
                    si.name,
                    si.posting_date,
                    si.due_date,
                    CASE
                        WHEN si.disable_rounded_total = 1
                            THEN si.grand_total
                        ELSE si.rounded_total
                    END AS grand_total,
                    si.outstanding_amount,
                    si.customer_name,
                    si.po_no,
                    si.po_date,
                    c.email_id as customer_email,
                    CONCAT_WS(' ', c.first_name, c.last_name) AS customer_full_name
                FROM
                    `tabSales Invoice` si
                LEFT JOIN
                    `tabCustomer` c ON si.customer = c.name
                WHERE
                    si.docstatus = 1
                    AND si.outstanding_amount > 0
                    AND si.due_date < CURDATE()
                    AND si.is_return = 0
                    AND si.currency = %s
                    AND si.company = %s
            """

            company = "ARBES TOOLS PVT LTD"
            currency = frappe.db.get_value("Company", company, "default_currency")
            currency_symbol = frappe.db.get_value("Currency", currency, "symbol")

            results = frappe.db.sql(sql_query, (currency, company), as_dict=True)

            customer_dict = {}

            for customer in results:
                if customer.customer_name not in customer_dict:
                    customer_dict[customer.customer_name] = []
                customer_dict[customer.customer_name].append(customer)

            for customer_name, invoices in customer_dict.items():
                message_template = f"""
                    Dear <strong>{invoices[0].customer_full_name or customer_name}</strong>,<br><br>

                    We would like to bring to your kind attention that the invoice(s) listed below remain outstanding beyond the agreed payment terms. We would appreciate your assistance in arranging payment at your earliest convenience and confirming the expected payment date.
                    <br><br>

                    <table border="1" cellpadding="5" cellspacing="0">
                        <tr>
                            <th>Invoice No.</th>
                            <th>Invoice Date</th>
                            <th>PO No</th>
                            <th>PO Date</th>
                            <th>Invoice Amount</th>
                            <th>Outstanding Amount</th>
                            <th>Due Date</th>
                        </tr>
                """

                total_outstanding = 0
                total_grand_total = 0

                for invoice in invoices:
                    message_template += f"""
                            <tr>
                                <td>{invoice.name}</td>
                                <td>{invoice.posting_date.strftime('%d/%m/%Y')}</td>
                                <td>{invoice.po_no}</td>
                                <td>{invoice.po_date.strftime('%d/%m/%Y') if invoice.po_date else ''}</td>
                                <td>{currency_symbol} {invoice.grand_total:,.2f}</td>
                                <td>{currency_symbol} {invoice.outstanding_amount:,.2f}</td>
                                <td>{invoice.due_date.strftime('%d/%m/%Y')}</td>
                            </tr>
                    """
                    total_outstanding += invoice.outstanding_amount
                    total_grand_total += invoice.grand_total

                message_template += f"""
                        <tr>
                            <td colspan="4"><strong>Total</strong></td>
                            <td><strong>{currency_symbol} {total_grand_total:,.2f}</td>
                            <td><strong>{currency_symbol} {total_outstanding:,.2f}</td>
                            <td></td>
                        </tr>
                    </table>
                    <br>
                    For your ready reference, our bank details are:<br>
                    <strong>Beneficiary:</strong> Arbes Tools Private Limited<br>
                    <strong>Bank:</strong> Union Bank of India<br>
                    <strong>Branch:</strong> Mahape Branch, Navi Mumbai, Maharashtra 400710<br>
                    <strong>IFSC:</strong> UBIN0555967<br>
                    <strong>Account No.:</strong> 559605010003018<br>
                    <br>

                    We appreciate your prompt attention to this matter and look forward to your confirmation. In the event payment has already been made, please share the transaction details so we may update our records.
                    <br><br>

                    Thanking you, and with kind regards,<br><br>
                    Accounts Payable Team<br><br>

                    <img src="https://arbestools.frappe.cloud/files/Sudhakar%20Shindhe%20email%20signature.jpg?fid=b97d1774b1"
                        style="max-width: 500px; height: auto;">
                """

                if invoices[0].customer_email:
                    frappe.sendmail(
                        sender="accounts@arbestools.com",
                        recipients=[invoices[0].customer_email],
                        # recipients=["accounts@arbestools.com"],
                        cc=["accounting@arbestools.com"],
                        subject="Payment Reminder – Overdue Invoices",  # noqa: RUF001
                        message=message_template
                    )
                else:
                    frappe.sendmail(
                        sender="accounts@arbestools.com",
                        recipients = ["accounts@arbestools.com"],
                        cc=["accounting@arbestools.com"],
                        subject = "Payment Reminder – Overdue Invoices",  # noqa: RUF001
                        message = message_template
                    )
                    frappe.log_error( "Overdue Invoice Payment Reminder Domestic Customer", f"No email found for customer: {customer_name}")
        except Exception as e:
            frappe.log_error( "Error Overdue Invoice Payment Reminder Domestic Customer", f"Error in sending overdue invoice payment reminder: {str(e)}")  # noqa: RUF010


def send_due_invoice_payment_reminder_domestic_customer():

    try:
        today = getdate(nowdate())
        reminder_due_date = add_days(today, days=(6))

        company = "ARBES TOOLS PVT LTD"

        currency = frappe.db.get_value("Company", company, "default_currency")

        currency_symbol = frappe.db.get_value("Currency", currency, "symbol") or currency

        sql_query = """
            SELECT DISTINCT
                si.name,
                si.customer,
                si.customer_name
            FROM `tabSales Invoice` si
            INNER JOIN `tabPayment Schedule` ps
                ON ps.parent = si.name
            WHERE
                si.docstatus = 1
                AND si.is_return = 0
                AND si.company = %s
                AND si.currency = %s
                AND ps.due_date = %s
                AND ps.outstanding > 0
        """

        results = frappe.db.sql(
            sql_query,
            (company, currency, reminder_due_date),
            as_dict=True
        )

        customer_dict = {}

        for invoice in results:

            if invoice.customer not in customer_dict:
                customer_name = frappe.db.get_value(
                    "Customer",
                    invoice.customer,
                    ["first_name", "last_name"],
                    as_dict=True
                )

                full_name = " ".join(filter(None, [
                    customer_name.first_name,
                    customer_name.last_name
                ])) or invoice.customer_name

                customer_dict[invoice.customer] = {
                    "customer_name": full_name,
                    "customer_email": frappe.db.get_value("Customer", invoice.customer, "email_id"),
                    "invoices": []
                }

            try:
                si_doc = frappe.get_doc(
                    "Sales Invoice",
                    invoice.name
                )

                invoice_schedule_list = []

                invoice_total = (
                    si_doc.grand_total
                    if si_doc.disable_rounded_total
                    else si_doc.rounded_total
                )

                remaining_paid = flt(invoice_total) - flt(si_doc.outstanding_amount)

                payment_schedules = sorted(si_doc.payment_schedule, key=lambda x: getdate(x.due_date))

                for ps in payment_schedules:

                    scheduled_amount = flt(ps.payment_amount)

                    if scheduled_amount <= 0:
                        continue

                    # Allocate paid amount against installments in due-date order
                    paid_amount = min(scheduled_amount, remaining_paid)

                    remaining_paid -= paid_amount

                    # Calculate installment-wise outstanding
                    schedule_outstanding = scheduled_amount - paid_amount

                    if (getdate(ps.due_date) <= reminder_due_date and schedule_outstanding > 0):
                        invoice_schedule_list.append({
                            "invoice_no": si_doc.name,
                            "po_no": si_doc.po_no,
                            "po_date": si_doc.po_date,
                            "posting_date": si_doc.posting_date,
                            "grand_total": invoice_total,
                            "due_date": ps.due_date,
                            "payment_term": ps.payment_term,
                            "outstanding_amount": schedule_outstanding
                        })

                if invoice_schedule_list:
                    customer_dict[invoice.customer][
                        "invoices"
                    ].extend(invoice_schedule_list)

            except Exception as e:

                frappe.log_error(
                    "Error Due Invoice Payment Reminder",
                    f"Error in sending due invoice payment reminder: {str(e)}"  # noqa: RUF010
                )

        # Customer-wise reminder processing
        for _customer, customer_data in customer_dict.items():

            invoice_list = customer_data["invoices"]

            if not invoice_list:
                continue

            total_outstanding = sum(
                flt(row["outstanding_amount"])
                for row in invoice_list
            )

            # Prepare email data
            email_data = {
                "customer": customer_data["customer_name"],
                "company": company,
                "currency_symbol": currency_symbol,
                "invoices": invoice_list,
                "total_outstanding": total_outstanding
            }

            message_template = f"""
                Dear <strong>{customer_data["customer_name"]}</strong>,<br><br>

                We would like to draw your attention to the following payments, which will fall due within the next seven days as per the agreed payment terms. Kindly arrange for their release by the respective due dates and confirm the scheduled payment dates.
                <br><br>

                <table border="1" cellpadding="5" cellspacing="0">
                    <tr>
                        <th>Invoice No.</th>
                        <th>Invoice Date</th>
                        <th>PO No</th>
                        <th>PO Date</th>
                        <th>Invoice Amount</th>
                        <th>Outstanding Amount</th>
                        <th>Due Date</th>
                    </tr>
            """

            total_grand_total = 0
            total_outstanding_total = 0
            added_invoice_list = []

            for invoice in invoice_list:
                message_template += f"""
                    <tr>
                        <td>{invoice["invoice_no"]}</td>
                        <td>{invoice["posting_date"].strftime('%d/%m/%Y')}</td>
                        <td>{invoice["po_no"]}</td>
                        <td>{invoice["po_date"].strftime('%d/%m/%Y') if invoice["po_date"] else ''}</td>
                        <td>{currency_symbol} {invoice["grand_total"]:,.2f}</td>
                        <td>{currency_symbol} {invoice["outstanding_amount"]:,.2f}</td>
                        <td>{invoice["due_date"].strftime('%d/%m/%Y')}</td>
                    </tr>
                """
                total_outstanding_total += invoice["outstanding_amount"]
                if invoice["invoice_no"] not in added_invoice_list:
                    total_grand_total += invoice["grand_total"]
                    added_invoice_list.append(invoice["invoice_no"])

            message_template += f"""
                    <tr>
                        <td colspan="4"><strong>Total</strong></td>
                        <td><strong>{currency_symbol} {total_grand_total:,.2f}</td>
                        <td><strong>{currency_symbol} {total_outstanding_total:,.2f}</td>
                        <td></td>
                    </tr>
                </table>
                <br>

                Please let us know if any clarification or additional documentation is required to process these payments.<br>
                <br>
                For your ready reference, our bank details are:<br>
                <strong>Beneficiary:</strong> Arbes Tools Private Limited<br>
                <strong>Bank:</strong> Union Bank of India<br>
                <strong>Branch:</strong> Mahape Branch, Navi Mumbai, Maharashtra 400710<br>
                <strong>IFSC:</strong> UBIN0555967<br>
                <strong>Account No.:</strong> 559605010003018<br>
                <br>

                We appreciate your prompt attention to this matter and look forward to your confirmation. If payment has already been made, please share the transaction details so we can update our records.
                <br><br>

                Thanking you, and with kind regards,<br><br>
                Accounts Payable Team<br><br>

                <img src="https://arbestools.frappe.cloud/files/Sudhakar%20Shindhe%20email%20signature.jpg?fid=b97d1774b1"
                    style="max-width: 500px; height: auto;">
            """

            if customer_data["customer_email"]:
                frappe.sendmail(
                    sender="accounts@arbestools.com",
                    recipients=[customer_data["customer_email"]],
                    # recipients=["accounts@arbestools.com"],
                    cc=["accounting@arbestools.com"],
                    subject="Payment Reminder – Invoices Due Within the Next 7 Days | ARBES TOOLS PRIVATE LIMITED",  # noqa: RUF001
                    template="due_invoice_payment_reminder",
                    args=email_data
                )
            else:
                frappe.sendmail(
                    sender="accounts@arbestools.com",
                    recipients = ["accounts@arbestools.com"],
                    cc=["accounting@arbestools.com"],
                    subject = "Payment Reminder – Invoices Due Within the Next 7 Days | ARBES TOOLS PRIVATE LIMITED",  # noqa: RUF001
                    message = message_template
                )
                frappe.log_error( "Overdue Invoice Payment Reminder", f"No email found for customer: {customer_data['customer_name']}")

    except Exception as e:
        frappe.log_error(
            "Error in send_due_invoice_payment_reminder_domestic_customer",
            f"Error in sending due invoice payment reminder: {str(e)}"  # noqa: RUF010
        )


def generate_international_overdue_reminder_pdf(
    invoice,
    reminder_count
):
    """
    Generate one PDF for one Sales Invoice
    using the separate HTML template.
    """

    template_path = frappe.get_app_path(
        "arbes_customisation",
        "events",
        "html",
        "overdue_invoice_payment_reminder.html"
    )

    if not os.path.isfile(template_path):
        frappe.throw(
            _("Overdue reminder HTML template not found.")
        )

    with open(template_path, "r", encoding="utf-8") as file:  # noqa: UP015
        html_template = file.read()

    context = {
        "doc": invoice,
        "reminder_count": reminder_count,
        "reminder_date": getdate(nowdate()).strftime("%Y-%m-%d"),
        "outstanding_amount": invoice.outstanding_amount,
        "overdue_days": (
            getdate(now_datetime()) - getdate(invoice.due_date)
        ).days
    }

    html = frappe.render_template(
        html_template,
        context
    )

    pdf = get_pdf(
        html,
        options={
            "page-size": "A4",
            "orientation": "Portrait",
            "margin-top": "12mm",
            "margin-bottom": "12mm",
            "margin-left": "12mm",
            "margin-right": "12mm"
        }
    )

    if not pdf:
        frappe.throw(
            _("Unable to generate overdue reminder PDF for {0}").format(
                invoice.name
            )
        )

    return pdf



def upload_international_reminder_to_drive(
    invoice,
    pdf,
    reminder_count
):
    """
    Upload reminder PDF into:

    ERPNext_Linkfiles /
        ERPNext_Accounts /
            Customer Payment Reminders /
                Customer /
                    Invoice_Reminder.pdf
    """

    session = get_drive_session()

    # Get customer-specific folder
    customer_folder_id = get_customer_payment_reminder_folder_id(
        session,
        invoice.customer
    )

    overdue_date = str(invoice.due_date)
    outstanding = f"{flt(invoice.outstanding_amount):.2f}"

    base_name = (
        f"{invoice.name}_"
        f"{overdue_date}_"
        f"{outstanding}_"
        f"{reminder_count}.pdf"
    )

    # Upload without overwriting previous reminders
    uploaded = upload_bytes(
        session,
        customer_folder_id,
        base_name,
        pdf,
        "application/pdf"
    )

    # Attach Google Drive URL to Sales Invoice
    attach_drive_file(
        invoice,
        uploaded
    )

    return uploaded


@frappe.whitelist()
def overdue_invoice_payment_reminder_international_customer():
    """
    Every Monday:
    1. Find overdue international invoices.
    2. Generate individual reminder PDFs.
    3. Upload PDFs to Google Drive.
    """

    if now_datetime().weekday() != 0:
        return {
            "success": True,
            "message": "Today is not Monday."
        }

    try:

        company = "ARBES TOOLS PVT LTD"

        currency = frappe.db.get_value(
            "Company",
            company,
            "default_currency"
        )

        if not currency:
            frappe.throw(
                _("Default currency not configured for {0}").format(
                    company
                )
            )

        sql_query = """
            SELECT
                si.name,
                si.customer,
                si.customer_name,
                si.company,
                si.currency,
                si.posting_date,
                si.due_date,
                CASE
                    WHEN si.disable_rounded_total = 1
                        THEN si.grand_total
                    ELSE si.rounded_total
                END AS grand_total,
                si.outstanding_amount,
                si.po_no,
                si.po_date

            FROM
                `tabSales Invoice` si

            WHERE
                si.docstatus = 1
                AND si.outstanding_amount > 0
                AND si.due_date < CURDATE()
                AND si.is_return = 0
                AND si.currency != %s
                AND si.company = %s

            ORDER BY
                si.customer,
                si.due_date ASC
        """

        results = frappe.db.sql(
            sql_query,
            (currency, company),
            as_dict=True
        )

        summary = {
            "total_invoices": len(results),
            "successful": 0,
            "failed": 0,
            "skipped": 0,
            "details": []
        }

        for row in results:

            try:

                # Get complete Sales Invoice document
                invoice = frappe.get_doc(
                    "Sales Invoice",
                    row.name
                )

                # Next reminder number
                reminder_count = get_next_international_reminder_count(invoice)

                # Generate individual invoice PDF
                pdf = generate_international_overdue_reminder_pdf(
                    invoice,
                    reminder_count
                )

                # Upload PDF to Google Drive
                uploaded = upload_international_reminder_to_drive(
                    invoice,
                    pdf,
                    reminder_count
                )

                summary["successful"] += 1

                summary["details"].append({
                    "invoice": invoice.name,
                    "customer": invoice.customer,
                    "reminder_count": reminder_count,
                    "file_name": uploaded["name"],
                    "drive_url": uploaded["webViewLink"],
                    "status": "Success"
                })

            except Exception:

                summary["failed"] += 1

                frappe.log_error(
                    title=(
                        "International Overdue Reminder Error - "
                        + row.name
                    ),
                    message=frappe.get_traceback()
                )

                summary["details"].append({
                    "invoice": row.name,
                    "status": "Failed",
                    "message": frappe.get_traceback()
                })

        frappe.log_error(
            title="International Overdue Reminder Summary",
            message=str(summary)
        )

    except Exception as e:
        frappe.log_error("Error Overdue Invoice Payment Reminder International Customer", str(e))
