import frappe
from frappe.utils import add_days, flt, getdate, now_datetime, nowdate


def overdue_invoice_payment_reminder_domestic_customer():
    # every monday i want to run this function and send email to all domestic customers who have overdue invoices

    if 1==1 or now_datetime().weekday() == 0:  # Check if today is Monday
        try:
            sql_query = """
                SELECT
                    si.name,
                    si.posting_date,
                    si.due_date,
                    si.rounded_total as grand_total,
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
                        sender=["accounts@arbestools.com"],
                        recipients=[invoices[0].customer_email],
                        # recipients=["accounts@arbestools.com"],
                        cc=["accounting@arbestools.com"],
                        subject="Payment Reminder – Overdue Invoices",  # noqa: RUF001
                        message=message_template
                    )
                    pass
                else:
                    frappe.sendmail(
                        sender=["accounts@arbestools.com"],
                        recipients = ["accounts@arbestools.com"],
                        cc=["accounting@arbestools.com"],
                        subject = "Payment Reminder – Overdue Invoices",  # noqa: RUF001
                        message = message_template
                    )
                    frappe.log_error( "Overdue Invoice Payment Reminder", f"No email found for customer: {customer_name}")
        except Exception as e:
            frappe.log_error( "Error Overdue Invoice Payment Reminder", f"Error in sending overdue invoice payment reminder: {str(e)}")  # noqa: RUF010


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
                customer_dict[invoice.customer] = {
                    "customer_name": (frappe.db.get_value("Customer", invoice.customer, "first_name") + frappe.db.get_value("Customer", invoice.customer, "last_name")) or invoice.customer_name,
                    "customer_email": frappe.db.get_value("Customer", invoice.customer, "email_id"),
                    "invoices": []
                }

            try:
                si_doc = frappe.get_doc(
                    "Sales Invoice",
                    invoice.name
                )

                invoice_schedule_list = []

                remaining_paid = (flt(si_doc.rounded_total) - flt(si_doc.outstanding_amount))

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
                            "grand_total": si_doc.rounded_total,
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
                    sender=["accounts@arbestools.com"],
                    recipients=[customer_data["customer_email"]],
                    # recipients=["accounts@arbestools.com"],
                    cc=["accounting@arbestools.com"],
                    subject="Payment Reminder – Invoices Due Within the Next 7 Days | ARBES TOOLS PRIVATE LIMITED",  # noqa: RUF001
                    template="due_invoice_payment_reminder",
                    args=email_data
                )
            else:
                frappe.sendmail(
                    sender=["accounts@arbestools.com"],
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
