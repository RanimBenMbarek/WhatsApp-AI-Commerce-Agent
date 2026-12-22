
from datetime import datetime
from decimal import Decimal

from app.schemas.invoice import InvoiceData, InvoiceLineItem
from app.services.invoice_pdf_service import render_invoice_pdf


def test_render_invoice_pdf_returns_valid_pdf_bytes():
    invoice = InvoiceData(
        invoice_number="INV-TEST-001",
        issued_at=datetime(2026, 10, 24),
        order_number="ORD-TEST-001",
        order_status="confirmed",
        payment_status="unpaid",
        seller_name="Demo Store",
        seller_address="123 Example Street",
        seller_contact="contact@example.com",
        customer_name="Test Customer",
        shipping_address={
            "street": "45 Example Road",
            "city": "Sfax",
            "country": "Tunisia",
        },
        items=[
            InvoiceLineItem(
                product_name="Summer Dress",
                sku="DRESS-001",
                variant_description="Size M, Blue",
                quantity=2,
                unit_price=Decimal("25.00"),
                line_total=Decimal("50.00"),
            ),
        ],
        subtotal=Decimal("50.00"),
        shipping_fee=Decimal("5.00"),
        total=Decimal("55.00"),
        currency="TND",
    )

    pdf_bytes = render_invoice_pdf(invoice)

    assert pdf_bytes.startswith(b"%PDF-")
    assert len(pdf_bytes) > 500
