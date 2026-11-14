from collections import defaultdict
from difflib import SequenceMatcher
from unicodedata import normalize

from sqlalchemy import and_, select
from sqlalchemy.orm import Session

from backend.app.models.vendors import Vendor, VendorAlias, VendorBankAccount, VendorEvidence
from backend.app.schemas.vendors import DuplicateMatch, DuplicateSignal, VendorPolicy


def normalize_text(value: str) -> str:
    folded = normalize("NFKC", value).casefold()
    return " ".join("".join(char if char.isalnum() else " " for char in folded).split())


def current_evidence():
    return (
        VendorEvidence.verification_version == Vendor.verification_version,
        VendorEvidence.superseded_at.is_(None),
    )


def screen_duplicates(db: Session, vendor: Vendor, policy: VendorPolicy) -> list[DuplicateMatch]:
    # shortcut: tenant-wide comparison, move similarity search to indexed candidates for larger vendor catalogs.
    tenant_id = vendor.tenant_id
    names_by_vendor = defaultdict(set)
    for vendor_id, name in db.execute(select(VendorAlias.vendor_id, VendorAlias.normalized_name).where(
        VendorAlias.tenant_id == tenant_id,
    )):
        names_by_vendor[vendor_id].add(name)
    verified_types = defaultdict(set)
    verified_evidence = db.execute(select(VendorEvidence.vendor_id, VendorEvidence.evidence_type).join(
        Vendor, and_(Vendor.tenant_id == VendorEvidence.tenant_id, Vendor.vendor_id == VendorEvidence.vendor_id),
    ).where(VendorEvidence.tenant_id == tenant_id, VendorEvidence.verification_status == "VERIFIED",
            *current_evidence()))
    for vendor_id, kind in verified_evidence:
        verified_types[vendor_id].add(kind)

    bank_by_vendor = defaultdict(set)
    trusted_banks = db.execute(select(VendorBankAccount.vendor_id, VendorBankAccount.masked_account_reference)
        .join(VendorEvidence, and_(
            VendorEvidence.tenant_id == VendorBankAccount.tenant_id,
            VendorEvidence.vendor_id == VendorBankAccount.vendor_id,
            VendorEvidence.evidence_id == VendorBankAccount.evidence_id,
        )).join(Vendor, and_(
            Vendor.tenant_id == VendorBankAccount.tenant_id, Vendor.vendor_id == VendorBankAccount.vendor_id,
        )).where(
            VendorBankAccount.tenant_id == tenant_id, VendorBankAccount.verification_status == "VERIFIED",
            VendorBankAccount.verification_version == Vendor.verification_version,
            VendorEvidence.evidence_type == "BANK", VendorEvidence.verification_status == "VERIFIED",
            *current_evidence(),
        ))
    for vendor_id, reference in trusted_banks:
        bank_by_vendor[vendor_id].add(reference)

    matches = []
    aliases = names_by_vendor[vendor.vendor_id]
    address = normalize_text(vendor.address)
    candidates = db.scalars(select(Vendor).where(
        Vendor.tenant_id == tenant_id, Vendor.vendor_id != vendor.vendor_id,
        Vendor.status.in_(("PENDING_VERIFICATION", "PENDING_REVIEW", "VERIFIED", "ACTIVE", "SUSPENDED")),
    ).order_by(Vendor.vendor_id))
    for candidate in candidates:
        candidate_id = candidate.vendor_id
        other_aliases = names_by_vendor[candidate_id]
        signals = []
        if vendor.gstin and vendor.gstin == candidate.gstin:
            strength = "STRONG" if "IDENTITY" in verified_types[candidate_id] else "REVIEW"
            signals.append(DuplicateSignal(kind="gstin", strength=strength))
        if vendor.registration_number == candidate.registration_number:
            strength = "STRONG" if "REGISTRATION" in verified_types[candidate_id] else "REVIEW"
            signals.append(DuplicateSignal(kind="registration_number", strength=strength))
        if vendor.normalized_name == candidate.normalized_name:
            signals.append(DuplicateSignal(kind="legal_name", strength="REVIEW"))
        elif similar(vendor.normalized_name, candidate.normalized_name, policy.name_similarity_threshold):
            signals.append(DuplicateSignal(kind="similar_name", strength="REVIEW"))
        if vendor.normalized_name in other_aliases or candidate.normalized_name in aliases or aliases & other_aliases:
            signals.append(DuplicateSignal(kind="alias", strength="REVIEW"))
        if similar(address, normalize_text(candidate.address), policy.address_similarity_threshold):
            signals.append(DuplicateSignal(kind="address", strength="REVIEW"))
        if bank_by_vendor[vendor.vendor_id] & bank_by_vendor[candidate_id]:
            signals.append(DuplicateSignal(kind="bank_reference", strength="REVIEW"))
        if signals:
            matches.append(DuplicateMatch(vendor_id=candidate_id, signals=signals))
    return matches


def similar(first: str, second: str, threshold: float) -> bool:
    if first == second:
        return True
    left, right = sorted((first, second))
    return SequenceMatcher(None, left, right, autojunk=False).ratio() >= threshold
