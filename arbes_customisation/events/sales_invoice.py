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
                    c.email_id as customer_email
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
                    <p>Dear <strong>{customer_name}</strong>,</p>

                    <p>We would like to draw your attention to the outstanding payments listed below, which are overdue as per the agreed payment terms. We request your assistance in arranging their prompt release and confirming the expected payment date.</p>

                    <table border="1" cellpadding="5" cellspacing="0">
                        <tr>
                            <th>Invoice No.</th>
                            <th>Invoice Date</th>
                            <th>PO No. & Date</th>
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
                                <td>{invoice.po_no} {"/" + invoice.po_date.strftime('%d/%m/%Y') if invoice.po_date else ''}</td>
                                <td>{currency_symbol} {invoice.grand_total:,.2f}</td>
                                <td>{currency_symbol} {invoice.outstanding_amount:,.2f}</td>
                                <td>{invoice.due_date.strftime('%d/%m/%Y')}</td>
                            </tr>
                    """
                    total_outstanding += invoice.outstanding_amount
                    total_grand_total += invoice.grand_total

                message_template += f"""
                        <tr>
                            <td colspan="3"><strong>Total</strong></td>
                            <td><strong>{currency_symbol} {total_grand_total:,.2f}</td>
                            <td><strong>{currency_symbol} {total_outstanding:,.2f}</td>
                            <td></td>
                        </tr>
                    </table>
                    <p>Copies of the invoices are attached for your reference.</p>

                    <p>Please remit the payment to our bank account:</p>
                    <p><strong>Beneficiary:</strong> Arbes Tools Pvt. Ltd.</p>
                    <p><strong>Bank:</strong> UNION BANK OF INDIA</p>
                    <p><strong>Branch:</strong> MAHAPE BRANCH</p>
                    <p><strong>Account No.:</strong> 559605010003018</p>
                    <p><strong>IFSC:</strong>  UBIN0555967</p>
                    <p><strong>SWIFT:</strong> N/A</p>

                    <p>Kindly mention the invoice numbers in the payment reference and share the remittance advice / UTR number once payment is made.</p>

                    <p>If payment has already been processed, please share the transaction details so that we can reconcile our records.</p>

                    <p>Thank you for your prompt attention.</p>
                    <br>
                    <p>Warm Regards</p>
                    <p>Accounts Payable Team</p><br>

                    <img src="https://arbestools.frappe.cloud/files/Sudhakar%20Shindhe%20email%20signature.jpg?fid=b97d1774b1"
                        style="max-width: 500px; height: auto;">
                """

                if invoices[0].customer_email:
                    frappe.sendmail(
                        # recipients=[invoices[0].customer_email],
                        recipients=["opp1@arbestools.com"],
                        subject="Payment Reminder – Overdue Invoices",  # noqa: RUF001
                        message=message_template
                    )
                    pass
                else:
                    frappe.sendmail(
                        recipients = ["opp1@arbestools.com"],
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
                    "customer_name": invoice.customer_name,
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
                <p>Dear <strong>{customer_data["customer_name"]}</strong>,</p>

                <p>We would like to draw your attention to the following payments, which will fall due within the next seven days as per the agreed payment terms. Kindly arrange for their release by the respective due dates and confirm the scheduled payment dates.</p>

                <table border="1" cellpadding="5" cellspacing="0">
                    <tr>
                        <th>Invoice No.</th>
                        <th>Invoice Date</th>
                        <th>PO No. & Date</th>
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
                        <td>{invoice["po_no"]} {"/" + invoice["po_date"].strftime('%d/%m/%Y') if invoice["po_date"] else ''}</td>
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
                        <td colspan="3"><strong>Total</strong></td>
                        <td><strong>{currency_symbol} {total_grand_total:,.2f}</td>
                        <td><strong>{currency_symbol} {total_outstanding_total:,.2f}</td>
                        <td></td>
                    </tr>
                </table>
                <p>Copies of the invoices are attached for your reference. Please let us know if any clarification or additional documentation is required to process these payments.</p>

                <p>Please remit the payment to our bank account:</p>
                <p><strong>Beneficiary:</strong> Arbes Tools Pvt. Ltd.</p>
                <p><strong>Bank:</strong> UNION BANK OF INDIA</p>
                <p><strong>Branch:</strong> MAHAPE BRANCH</p>
                <p><strong>Account No.:</strong> 559605010003018</p>
                <p><strong>IFSC:</strong>  UBIN0555967</p>
                <p><strong>SWIFT:</strong> N/A</p>

                <p>Kindly mention the invoice numbers in the payment reference and share the remittance advice / UTR number once payment is made.</p>

                <p>If payment has already been processed, please share the transaction details so that we can reconcile our records.</p>

                <p>Thank you for your continued cooperation.</p>
                <br>
                <p>Warm Regards</p>
                <p>Accounts Payable Team</p><br>

                <img src="https://arbestools.frappe.cloud/files/Sudhakar%20Shindhe%20email%20signature.jpg?fid=b97d1774b1"
                    style="max-width: 500px; height: auto;">
            """

            if customer_data["customer_email"]:
                frappe.sendmail(
                    # recipients=[customer_data["customer_email"]],
                    recipients=["opp1@arbestools.com"],
                    subject="Payment Reminder – Invoices Due Within the Next 7 Days | ARBES TOOLS PRIVATE LIMITED",  # noqa: RUF001
                    template="due_invoice_payment_reminder",
                    args=email_data
                )
            else:
                frappe.sendmail(
                    recipients = ["opp1@arbestools.com"],
                    subject = "Payment Reminder – Invoices Due Within the Next 7 Days | ARBES TOOLS PRIVATE LIMITED",  # noqa: RUF001
                    message = message_template
                )
                frappe.log_error( "Overdue Invoice Payment Reminder", f"No email found for customer: {customer_data["customer_name"]}")

    except Exception as e:
        frappe.log_error(
            "Error in send_due_invoice_payment_reminder_domestic_customer",
            f"Error in sending due invoice payment reminder: {str(e)}"  # noqa: RUF010
        )
