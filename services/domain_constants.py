"""Alan genelinde paylaşılan sabitler (roller, ürün türleri, mevzuat sınıfları ve imza rolleri)."""

VALID_ROLES = ("admin", "yetkili", "sayimci")

ROLE_LABELS = {
    "admin": "Yönetici",
    "yetkili": "Yetkili",
    "sayimci": "Sayımcı",
}

REG_TYPES = ("normal", "kirmizi", "yesil", "mor", "turuncu", "kontrole_tabi")

REG_LABELS = {
    "normal": "Normal",
    "kirmizi": "Kırmızı Reçete",
    "yesil": "Yeşil Reçete",
    "mor": "Mor Reçete",
    "turuncu": "Turuncu Reçete",
    "kontrole_tabi": "Kontrole Tabi",
}

VALID_PRODUCT_KINDS = ("ilac", "urun")

KIND_DRUG = frozenset({"ilac", "drug", "receteli", "karekod", "karekodlu"})

KIND_PROD = frozenset({"urun", "product", "otc", "itriyat", "dermokozmetik", "medikal", "diger"})

SIGNATURE_ROLES = {
    "sorumlu": "Sayım Sorumlusu",
    "eczaci": "Eczacı / Mesul Müdür",
    "denetci": "Kontrol / Onay",
}
