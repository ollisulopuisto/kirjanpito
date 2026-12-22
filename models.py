from datetime import date
from decimal import ROUND_HALF_UP, Decimal

from pydantic import BaseModel, field_validator, model_validator


class Paakirjavienti(BaseModel):
    account_number: int
    account_name: str
    date: date
    voucher_id: str  # Tosite (e.g. T1/25, OL59/25)
    partner: str | None = None
    description: str
    debit: Decimal = Decimal(0)
    credit: Decimal = Decimal(0)
    balance: Decimal

    @field_validator("debit", "credit", "balance", mode="before")
    @classmethod
    def parse_finnish_decimal(cls, v):
        if isinstance(v, str):
            if not v.strip():
                return Decimal(0)
            return Decimal(v.replace(",", ".").replace("\xa0", "").strip())
        return v


class Pankkitapahtuma(BaseModel):
    id: str
    date: date
    amount: Decimal
    currency: str
    description: str
    payee_name: str | None = None
    merchant: str | None = None
    reference: str | None = None
    amount_eur: Decimal | None = None  # Converted amount
    account_id: str | None = None  # Added field


class Tasevienti(BaseModel):
    account_number: int | None = None
    account_name: str
    balance: Decimal

    @field_validator("balance", mode="before")
    @classmethod
    def parse_finnish_decimal(cls, v):
        if isinstance(v, str):
            if not v.strip():
                return Decimal(0)
            return Decimal(v.replace(",", ".").replace("\xa0", "").strip())
        return v


class IncomingInvoice(BaseModel):
    file_path: str | None = None
    supplier_name: str | None = None
    supplier_y_tunnus: str | None = None
    invoice_number: str | None = None
    invoice_date: date | None = None
    due_date: date | None = None
    iban: str | None = None
    bic: str | None = None
    reference_number: str | None = None
    virtual_barcode: str | None = None
    total_amount: Decimal = Decimal("0.00")
    net_amount: Decimal | None = None
    vat_amount: Decimal | None = None
    # Osuutena (25,5 % on 0.255), ei prosentteina. Sama yksikkö kuin
    # rebuild_accounting.resolve_transaction_details ja invoice_booking
    # käyttävät, jottei kanta muutu matkalla laskulta tositteeksi.
    vat_rate: Decimal | None = None
    currency: str = "EUR"
    suggested_debit_account: int | None = None
    # "text" jos PDF:ssä oli tekstikerros, "ocr" jos se luettiin kuvasta.
    text_source: str | None = None
    # Tunnistetun toimittajaprofiilin nimi, jos jokin osui.
    profile_name: str | None = None
    # 2880 ei ole tilikartassa lainkaan; Ostovelat on 2871.
    suggested_credit_account: int = 2871  # Ostovelat
    # Mitä ostettiin, jos se tiedetään (kululasku). Menee tositteen selitteeseen.
    description: str | None = None


class SalesInvoiceRow(BaseModel):
    description: str
    quantity: Decimal = Decimal(1)
    unit_price: Decimal  # veroton yksikköhinta
    unit: str = "kpl"
    vat_rate: Decimal = Decimal("25.5")  # Suomen yleinen kanta 1.9.2024 alkaen
    # Verottoman rivin peruste laskulle (AVL 209 f §), esim. "AVL 45 §".
    vat_exemption_reason: str | None = None
    # Alennus joko prosentteina tai alennettuna verottomana yksikköhintana.
    discount_percent: Decimal | None = None
    discounted_price: Decimal | None = None
    # Rivin selite laskulle (Finvoicessa RowFreeText).
    note: str | None = None

    @field_validator("discount_percent")
    @classmethod
    def alennus_0_100(cls, v):
        if v is not None and not Decimal(0) <= v <= Decimal(100):
            raise ValueError("Alennuksen pitää olla 0–100 %.")
        return v

    @field_validator("discounted_price")
    @classmethod
    def alennettu_hinta_ei_negatiivinen(cls, v):
        if v is not None and v < 0:
            raise ValueError("Alennettu hinta ei voi olla negatiivinen.")
        return v

    @model_validator(mode="after")
    def alennettu_hinta_enintaan_yksikkohinta(self):
        if self.discounted_price is not None and self.discounted_price > self.unit_price:
            raise ValueError("Alennettu hinta ei voi ylittää yksikköhintaa.")
        return self

    @property
    def gross(self) -> Decimal:
        """Veroton rivisumma ennen alennusta."""
        # Laskutuksessa pyöristetään lähimpään senttiin, tasan puolikkaat ylös.
        # Decimalin oletus on pankkiirin pyöristys, joka vinouttaisi summia.
        return (self.quantity * self.unit_price).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    @property
    def discount(self) -> Decimal:
        """Alennus euroina (veroton)."""
        if self.discounted_price is not None:
            discounted = (self.quantity * self.discounted_price).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
            return self.gross - discounted
        if self.discount_percent:
            return (self.gross * self.discount_percent / Decimal(100)).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP
            )
        return Decimal("0.00")

    @property
    def net(self) -> Decimal:
        return self.gross - self.discount

    @property
    def vat(self) -> Decimal:
        return (self.net * self.vat_rate / Decimal(100)).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP
        )

    @property
    def total(self) -> Decimal:
        return self.net + self.vat


class SalesInvoice(BaseModel):
    invoice_number: str
    invoice_date: date
    due_date: date

    seller_name: str
    seller_y_tunnus: str
    seller_iban: str
    seller_bic: str | None = None
    seller_ovt: str | None = None
    seller_operator: str | None = None
    # Katuosoitteessa voi olla useita rivejä (esim. c/o), erottimena rivinvaihto.
    seller_street: str | None = None
    seller_postcode: str | None = None
    seller_city: str | None = None
    seller_country_code: str = "FI"

    buyer_name: str
    buyer_email: str | None = None
    buyer_y_tunnus: str | None = None
    buyer_ovt: str | None = None
    buyer_operator: str | None = None
    buyer_street: str | None = None
    buyer_postcode: str | None = None
    buyer_city: str | None = None
    buyer_country_code: str = "FI"
    # Asiakkaan viite (Finvoice BuyerReferenceIdentifier, EN 16931 BT-10),
    # esim. tilaajan nimi tai kustannuspaikka, jolle lasku ohjataan.
    buyer_reference: str | None = None

    reference_number: str | None = None
    currency: str = "EUR"
    # Maksuehdot Finvoicea varten. Korko None = "korkolain mukainen".
    payment_notice_days: int | None = None
    late_interest_percent: Decimal | None = None
    rows: list[SalesInvoiceRow]

    @field_validator("rows")
    @classmethod
    def vahintaan_yksi_rivi(cls, v):
        if not v:
            raise ValueError("Myyntilaskulla on oltava vähintään yksi rivi.")
        return v

    @model_validator(mode="after")
    def erapaiva_ei_ennen_laskupaivaa(self):
        if self.due_date < self.invoice_date:
            raise ValueError(
                f"Eräpäivä {self.due_date} on ennen laskun päivää {self.invoice_date}."
            )
        return self

    @property
    def net_total(self) -> Decimal:
        return sum((r.net for r in self.rows), Decimal("0.00"))

    @property
    def vat_total(self) -> Decimal:
        return sum((r.vat for r in self.rows), Decimal("0.00"))

    @property
    def total(self) -> Decimal:
        return self.net_total + self.vat_total

    def vat_exemption_reasons(self):
        """Verottomien rivien perusteet, kukin kerran, rivijärjestyksessä."""
        reasons = []
        for r in self.rows:
            if r.vat_rate == 0 and r.vat_exemption_reason and r.vat_exemption_reason not in reasons:
                reasons.append(r.vat_exemption_reason)
        return reasons

    def vat_breakdown(self):
        """Verokannoittain: {kanta: (veroton, vero)}."""
        out = {}
        for r in self.rows:
            net, vat = out.get(r.vat_rate, (Decimal("0.00"), Decimal("0.00")))
            out[r.vat_rate] = (net + r.net, vat + r.vat)
        return out
