import datetime
"""Données du garage CAR PLUS. Montants en ariary (entiers)."""
from django.conf import settings
from django.db import models, transaction
from django.db.models import Sum
from django.urls import reverse
from django.utils import timezone

from .photos import compresser_photo


def montant(**kw):
    return models.DecimalField(max_digits=14, decimal_places=0, default=0, **kw)



def numero_en_attente():
    """Numéro provisoire (hors ligne) : remplacé par le numéro officiel dès la synchronisation."""
    import secrets
    return "ATT-" + secrets.token_hex(3).upper()


def est_en_attente(numero):
    return bool(numero) and str(numero).startswith("ATT-")

class Client(models.Model):
    PARTICULIER, SOCIETE = "particulier", "societe"
    TYPES = [(PARTICULIER, "Particulier"), (SOCIETE, "Société")]
    LANGUES = [("fr", "Français"), ("mg", "Malgache")]

    type = models.CharField(max_length=12, choices=TYPES, default=PARTICULIER)
    nom = models.CharField("Nom / raison sociale", max_length=150)
    telephone = models.CharField("Téléphone", max_length=30, blank=True)
    telephone2 = models.CharField("Téléphone 2", max_length=30, blank=True)
    whatsapp = models.CharField("WhatsApp", max_length=30, blank=True)
    email = models.EmailField(blank=True)
    adresse = models.CharField(max_length=250, blank=True)
    nif = models.CharField("NIF", max_length=40, blank=True)
    stat = models.CharField("STAT", max_length=40, blank=True)
    contact = models.CharField("Personne à contacter", max_length=150, blank=True)
    facebook = models.CharField("Facebook / Messenger", max_length=200, blank=True,
                                help_text="Lien du profil ou de la page (ex. : facebook.com/rakoto.jean) ou nom d'utilisateur")
    CANAUX = [("appel", "Appel téléphonique"), ("sms", "SMS"), ("whatsapp", "WhatsApp"), ("facebook", "Facebook / Messenger"),
              ("email", "E-mail"), ("visite", "En personne")]
    canal_prefere = models.CharField("Préfère être contacté par", max_length=10, choices=CANAUX, default="appel")
    langue = models.CharField(max_length=2, choices=LANGUES, default="fr")
    accepte_rappels = models.BooleanField("Accepte les rappels", default=True)
    notes = models.TextField(blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)

    numero = models.CharField("ID client", max_length=20, blank=True, default="", editable=False)

    class Meta:
        ordering = ["nom"]

    def __str__(self):
        return self.nom

    def get_absolute_url(self):
        return reverse("client_detail", args=[self.pk])

    @property
    def code(self):
        if self.numero:                                   # numéro officiel (application synchronisée)
            return self.numero
        if self.pk and (not settings.SYNCHRO or self.pk < 10 ** 9):
            return f"CLI-{self.pk:06d}"
        return "CLI-(en attente)"

    @property
    def lien_facebook(self):
        f = self.facebook.strip()
        if not f:
            return ""
        if f.startswith("http"):
            return f
        if "facebook.com" in f or "fb.com" in f or "m.me" in f:
            return "https://" + f.lstrip("/")
        return "https://m.me/" + f.lstrip("@")

    @property
    def numero_whatsapp(self):
        num = "".join(c for c in (self.whatsapp or self.telephone) if c.isdigit())
        if num.startswith("0") and len(num) == 10:  # 034... -> 26134...
            num = "261" + num[1:]
        return num


class Vehicule(models.Model):
    CATEGORIES = [("voiture", "Voiture"), ("moto", "Moto"), ("utilitaire", "Utilitaire"), ("camion", "Camion")]
    CARBURANTS = [("", "—"), ("essence", "Essence"), ("diesel", "Diesel"), ("hybride", "Hybride"), ("electrique", "Électrique")]

    categorie = models.CharField("Catégorie", max_length=12, choices=CATEGORIES, default="voiture")
    immatriculation = models.CharField(max_length=20, unique=True)
    marque = models.CharField(max_length=60)
    modele = models.CharField("Modèle", max_length=60)
    annee = models.PositiveIntegerField("Année", null=True, blank=True)
    vin = models.CharField("VIN / n° de cadre", max_length=40, blank=True)
    moteur = models.CharField("Moteur", max_length=60, blank=True)
    carburant = models.CharField(max_length=12, choices=CARBURANTS, blank=True)
    couleur = models.CharField(max_length=30, blank=True)
    kilometrage = models.PositiveIntegerField("Kilométrage", default=0)
    proprietaire = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="vehicules", verbose_name="Propriétaire")
    notes = models.TextField(blank=True)
    cree_le = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["immatriculation"]

    def __str__(self):
        return f"{self.immatriculation} — {self.marque} {self.modele}"

    def save(self, *a, **kw):
        self.immatriculation = self.immatriculation.upper().replace(" ", "")
        super().save(*a, **kw)

    def get_absolute_url(self):
        return reverse("vehicule_detail", args=[self.pk])

    def releves_km(self):
        """Relevés de kilométrage connus (date, km), du plus ancien au plus récent."""
        pts = [(o.date_reception.date(), o.kilometrage) for o in self.ordres.exclude(statut="annule")
               if o.kilometrage]
        pts += [(e.fait_le, e.fait_km) for e in self.entretiens.all() if e.fait_km]
        return sorted(set(pts))

    def km_par_jour(self):
        """Moyenne de km parcourus par jour, calculée sur l'historique du garage."""
        pts = self.releves_km()
        if len(pts) < 2:
            return None
        (d0, k0), (d1, k1) = pts[0], pts[-1]
        jours = (d1 - d0).days
        if jours < 30 or k1 <= k0:
            return None
        return (k1 - k0) / jours

    def km_estime(self):
        """Kilométrage estimé aujourd'hui (dernier relevé + moyenne × jours écoulés)."""
        pts = self.releves_km()
        dernier_km = max([self.kilometrage] + [k for _, k in pts])
        rythme = self.km_par_jour()
        if not rythme or not pts:
            return dernier_km
        jours = (timezone.localdate() - pts[-1][0]).days
        return int(max(dernier_km, pts[-1][1] + rythme * jours))

    def a_surveiller(self):
        """Travaux conseillés refusés/reportés et recommandations des visites passées."""
        return self.ordres.exclude(statut="annule").exclude(travaux_refuses="", recommandations="").order_by("-date_reception")

    def problemes_recurrents(self):
        """Systèmes touchés au moins 2 fois : [(systeme, [ordres...])]."""
        res = {}
        for o in self.ordres.exclude(statut="annule").prefetch_related("systemes").order_by("date_reception"):
            for s in o.systemes.all():
                res.setdefault(s, []).append(o)
        return [(s, ords) for s, ords in res.items() if len(ords) >= 2]

    @transaction.atomic
    def changer_proprietaire(self, nouveau, utilisateur, date=None):
        ChangementProprietaire.objects.create(
            vehicule=self, ancien=self.proprietaire, nouveau=nouveau,
            date=date or timezone.localdate(), par=utilisateur)
        self.proprietaire = nouveau
        self.save(update_fields=["proprietaire"])


class ChangementProprietaire(models.Model):
    vehicule = models.ForeignKey(Vehicule, on_delete=models.CASCADE, related_name="changements")
    ancien = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="+")
    nouveau = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="+")
    date = models.DateField()
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-date", "-id"]


class Systeme(models.Model):
    """Partie du véhicule touchée (freins, train avant, moteur…), pour repérer les problèmes qui reviennent."""
    nom = models.CharField(max_length=60, unique=True)

    class Meta:
        ordering = ["nom"]
        verbose_name = "Système / organe"

    def __str__(self):
        return self.nom


class OrdreReparation(models.Model):
    NIVEAUX = [("", "—"), ("reserve", "Réserve"), ("1/4", "1/4"), ("1/2", "1/2"), ("3/4", "3/4"), ("plein", "Plein")]
    LIENS = [
        ("", "—"),
        ("meme", "Le même problème revient"),
        ("consequence", "Conséquence d'un problème précédent"),
        ("non_repare", "Dégât causé par un travail refusé ou reporté"),
        ("garantie", "Retour sous garantie (notre réparation)"),
    ]
    STATUTS = [
        ("recu", "Véhicule reçu"),
        ("diagnostic", "Diagnostic"),
        ("devis", "Devis à valider"),
        ("attente_pieces", "En attente de pièces"),
        ("reparation", "En réparation"),
        ("pret", "Prêt à livrer"),
        ("livre", "Livré"),
        ("annule", "Annulé"),
    ]
    STATUTS_ACTIFS = ["recu", "diagnostic", "devis", "attente_pieces", "reparation", "pret"]

    numero = models.CharField("N°", max_length=20, unique=True, editable=False)
    vehicule = models.ForeignKey(Vehicule, on_delete=models.PROTECT, related_name="ordres", verbose_name="Véhicule")
    client = models.ForeignKey(Client, on_delete=models.PROTECT, related_name="ordres", verbose_name="Client (payeur)")
    date_reception = models.DateTimeField("Reçu le", default=timezone.now)
    kilometrage = models.PositiveIntegerField("Kilométrage", default=0)
    deposant = models.CharField("Déposé par", max_length=120, blank=True)
    niveau_carburant = models.CharField("Niveau de carburant", max_length=8, choices=NIVEAUX, blank=True)
    accessoires = models.CharField("Objets / accessoires dans le véhicule", max_length=250, blank=True)
    etat_carrosserie = models.TextField("État de la carrosserie à la réception", blank=True)
    probleme = models.TextField("Problème signalé")
    systemes = models.ManyToManyField(Systeme, blank=True, related_name="ordres", verbose_name="Parties touchées")
    diagnostic = models.TextField(blank=True)
    cause = models.TextField("Cause trouvée", blank=True)
    travaux = models.TextField("Travaux réalisés", blank=True)
    recommandations = models.TextField("Recommandations pour plus tard", blank=True)
    travaux_refuses = models.TextField("Travaux conseillés refusés ou reportés par le client", blank=True)
    risque = models.TextField("Risque si ces travaux ne sont pas faits", blank=True)
    lie_a = models.ForeignKey("self", null=True, blank=True, on_delete=models.SET_NULL, related_name="suites",
                              verbose_name="Lié à la réparation")
    nature_lien = models.CharField("Nature du lien", max_length=12, choices=LIENS, blank=True)
    mecanicien = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="ordres", verbose_name="Mécanicien")
    statut = models.CharField(max_length=20, choices=STATUTS, default="recu")
    remise = montant()
    forfait = montant(verbose_name="Prix global (forfait)",
                      help_text="Si rempli, c'est ce montant qui est facturé ; les lignes sans prix apparaissent « inclus ».")
    numero_facture = models.CharField("N° de facture", max_length=20, blank=True, editable=False)
    date_facture = models.DateField(null=True, blank=True, editable=False)
    echeance = models.DateField("Échéance de paiement", null=True, blank=True)
    date_livraison = models.DateTimeField(null=True, blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date_reception"]

    def __str__(self):
        return f"OR {self.numero}"

    def get_absolute_url(self):
        return reverse("ordre_detail", args=[self.pk])

    def save(self, *a, **kw):
        if not self.numero and settings.SYNCHRO:
            self.numero = numero_en_attente()                 # le serveur donnera le vrai n° (sans doublon entre appareils)
        if not self.numero:
            annee = timezone.localdate().year
            dernier = OrdreReparation.objects.filter(numero__startswith=f"{annee}-").order_by("-numero").first()
            n = int(dernier.numero.split("-")[1]) + 1 if dernier else 1
            self.numero = f"{annee}-{n:05d}"
        super().save(*a, **kw)

    @property
    def total_pieces(self):
        return sum((l.total for l in self.lignes.all() if l.type == "piece"), 0)

    @property
    def total_main_oeuvre(self):
        return sum((l.total for l in self.lignes.all() if l.type == "mo"), 0)

    @property
    def sous_total(self):
        return self.forfait if self.forfait else self.total_pieces + self.total_main_oeuvre

    @property
    def total(self):
        """Total à payer (TTC si le garage applique une TVA)."""
        return self.total_ht + self.montant_tva

    @property
    def total_ht(self):
        return self.sous_total - self.remise

    @property
    def montant_tva(self):
        taux = Parametres.get().taux_tva
        return (self.total_ht * taux / 100).quantize(1) if taux else 0

    def etablir_facture(self):
        """Donne un numéro de facture définitif (FAC-000018…), une seule fois."""
        if self.numero_facture:
            return
        if not self.echeance:
            self.echeance = timezone.localdate() + datetime.timedelta(days=Parametres.get().delai_paiement)
        if settings.SYNCHRO:                                   # numéro FAC définitif donné par le serveur à la synchronisation
            self.numero_facture = numero_en_attente()
            self.date_facture = timezone.localdate()
            self.save(update_fields=["numero_facture", "date_facture", "echeance"])
            return
        with transaction.atomic():
            p = Parametres.objects.select_for_update().get(pk=Parametres.get().pk)
            self.numero_facture = f"FAC-{p.prochain_numero_facture:06d}"
            self.date_facture = timezone.localdate()
            p.prochain_numero_facture += 1
            p.save(update_fields=["prochain_numero_facture"])
            self.save(update_fields=["numero_facture", "date_facture", "echeance"])

    @property
    def paye(self):
        return self.paiements.filter(sens="recu").aggregate(s=Sum("montant"))["s"] or 0

    @property
    def reste(self):
        return self.total - self.paye

    @property
    def cout_pieces(self):
        return self.depenses.aggregate(s=Sum("montant"))["s"] or 0

    @property
    def marge(self):
        return self.total - self.cout_pieces

    @property
    def jours_atelier(self):
        fin = self.date_livraison or timezone.now()
        return (fin - self.date_reception).days

    @property
    def minutes_travail(self):
        return sum(p.minutes for p in self.pointages.all())

    def antecedents(self):
        """Ce qui s'est déjà passé sur ce véhicule et qui concerne cette réparation."""
        avant = self.vehicule.ordres.exclude(pk=self.pk).exclude(statut="annule") \
            .filter(date_reception__lt=self.date_reception).prefetch_related("systemes", "lignes")
        mes_sys = set(self.systemes.all())
        mes_pieces = {_norm(l.designation) for l in self.lignes.all() if l.type == "piece"}
        meme_partie, pieces = [], []
        for o in avant:
            communs = mes_sys & set(o.systemes.all())
            if communs:
                meme_partie.append({"ordre": o, "systemes": sorted(s.nom for s in communs),
                                    "jours": (self.date_reception - o.date_reception).days,
                                    "km": (self.kilometrage - o.kilometrage) if self.kilometrage and o.kilometrage else None})
            for l in o.lignes.all():
                n = _norm(l.designation)
                if l.type == "piece" and n and any(n in m or m in n for m in mes_pieces):
                    pieces.append({"ordre": o, "piece": l.designation,
                                   "jours": (self.date_reception - o.date_reception).days,
                                   "km": (self.kilometrage - o.kilometrage) if self.kilometrage and o.kilometrage else None})
        surveiller = [o for o in avant if o.travaux_refuses or o.recommandations]
        return {"meme_partie": meme_partie, "pieces": pieces, "surveiller": surveiller,
                "vide": not (meme_partie or pieces or surveiller)}


def _norm(txt):
    return " ".join(txt.lower().replace("-", " ").split())


class NoteVisite(models.Model):
    """Notes prises pendant la visite (qui, quand, quoi)."""
    ordre = models.ForeignKey(OrdreReparation, on_delete=models.CASCADE, related_name="notes")
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(auto_now_add=True)
    texte = models.TextField()

    class Meta:
        ordering = ["date"]


class Pointage(models.Model):
    """Temps de travail d'un mécanicien sur une réparation (démarrer / arrêter)."""
    ordre = models.ForeignKey(OrdreReparation, on_delete=models.CASCADE, related_name="pointages")
    mecanicien = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="pointages")
    debut = models.DateTimeField(default=timezone.now)
    fin = models.DateTimeField(null=True, blank=True)

    @property
    def minutes(self):
        return int(((self.fin or timezone.now()) - self.debut).total_seconds() // 60)


class TypeEntretien(models.Model):
    """Liste des noms d'entretien. Les dates de retour sont choisies par le garage à chaque fois."""
    nom = models.CharField(max_length=100, unique=True)
    intervalle_km = models.PositiveIntegerField("Tous les … km", null=True, blank=True)
    intervalle_mois = models.PositiveIntegerField("Tous les … mois", null=True, blank=True)

    class Meta:
        ordering = ["nom"]
        verbose_name = "Type d'entretien"

    def __str__(self):
        return self.nom


class Entretien(models.Model):
    """Carnet d'entretien : ce qui a été fait et quand le refaire (date et/ou kilométrage)."""
    vehicule = models.ForeignKey(Vehicule, on_delete=models.CASCADE, related_name="entretiens")
    designation = models.CharField("Entretien", max_length=150)
    ordre = models.ForeignKey(OrdreReparation, null=True, blank=True, on_delete=models.SET_NULL, related_name="entretiens")
    fait_le = models.DateField("Fait le")
    fait_km = models.PositiveIntegerField("Fait à (km)", null=True, blank=True)
    prochain_km = models.PositiveIntegerField("Prochain à (km)", null=True, blank=True)
    prochaine_date = models.DateField("Prochain le", null=True, blank=True)
    actif = models.BooleanField(default=True, help_text="Remplacé par un entretien plus récent du même type → inactif")

    class Meta:
        ordering = ["-fait_le", "-id"]

    def save(self, *a, **kw):
        super().save(*a, **kw)
        if self.actif:   # le nouvel entretien remplace l'ancien du même type
            anciens = Entretien.objects.filter(vehicule=self.vehicule, actif=True, designation__iexact=self.designation) \
                .exclude(pk=self.pk).filter(fait_le__lte=self.fait_le)
            Rappel.objects.filter(entretien__in=anciens, statut="a_faire").update(statut="annule", note="Entretien fait")
            anciens.update(actif=False)

    def etat(self, km_actuel=None, aujourd_hui=None):
        """'depasse', 'bientot' ou 'ok'."""
        aujourd_hui = aujourd_hui or timezone.localdate()
        km_actuel = km_actuel if km_actuel is not None else self.vehicule.km_estime()
        p = Parametres.get()
        etats = []
        if self.prochaine_date:
            j = (self.prochaine_date - aujourd_hui).days
            etats.append("depasse" if j < 0 else "bientot" if j <= p.alerte_jours else "ok")
        if self.prochain_km:
            k = self.prochain_km - km_actuel
            etats.append("depasse" if k < 0 else "bientot" if k <= p.alerte_km else "ok")
        for e in ("depasse", "bientot"):
            if e in etats:
                return e
        return "ok"


class LigneOrdre(models.Model):
    TYPES = [("piece", "Pièce"), ("mo", "Main-d'œuvre")]
    ordre = models.ForeignKey(OrdreReparation, on_delete=models.CASCADE, related_name="lignes")
    type = models.CharField(max_length=6, choices=TYPES, default="piece")
    designation = models.CharField("Désignation", max_length=200)
    quantite = models.DecimalField("Qté", max_digits=8, decimal_places=2, default=1)
    prix_unitaire = montant(verbose_name="Prix unitaire")

    @property
    def total(self):
        return (self.quantite * self.prix_unitaire).quantize(1)


def chemin_photo(instance, filename):
    dossier = "factures" if isinstance(instance, Depense) else "degats"
    return f"{dossier}/{timezone.localdate():%Y/%m}/{filename}"


class PhotoDegat(models.Model):
    ordre = models.ForeignKey(OrdreReparation, on_delete=models.CASCADE, related_name="photos")
    image = models.ImageField(upload_to=chemin_photo)
    legende = models.CharField("Légende", max_length=120, blank=True)
    ajoute_le = models.DateTimeField(auto_now_add=True)

    def save(self, *a, **kw):
        if self.image and not self.pk:
            self.image = compresser_photo(self.image)
        super().save(*a, **kw)


MODES = [("especes", "Espèces"), ("mobile", "Mobile Money"), ("virement", "Virement bancaire"), ("cheque", "Chèque"),
         ("carte", "Carte"), ("banque", "Banque (autre)")]
# Compte touché par chaque mode (feuille Paiements de l'Excel : Caisse / Banque / Mobile Money)
COMPTES = {"especes": "Caisse", "mobile": "Mobile Money"}


# Anciens codes de catégorie de dépense (avant la v1.14) → libellés des listes
ANCIENNES_CATEGORIES = {"pieces": "Achat de pièces", "consommables": "Consommables / huile", "salaires": "Salaires",
                        "transport": "Transport", "carburant": "Carburant", "electricite": "Électricité / Eau",
                        "internet": "Téléphone / Internet", "loyer": "Loyer", "outillage": "Outillage",
                        "entretien": "Entretien garage", "frais": "Frais bancaires / mobile money", "divers": "Autres"}


def compte_du_mode(mode):
    return COMPTES.get(mode, "Banque")


def prochain_numero(modele, champ, prefixe, annee):
    """Référence suivante, ex. ACH-2026-0007 (hors ligne en mode synchronisé : numéro « en attente »)."""
    if settings.SYNCHRO:
        return numero_en_attente()
    base = f"{prefixe}-{annee}-"
    nums = [int(x[len(base):]) for x in modele.objects.filter(**{champ + "__startswith": base}).values_list(champ, flat=True)
            if x[len(base):].isdigit()]
    return f"{base}{(max(nums) if nums else 0) + 1:04d}"


class ListeChoix(models.Model):
    """Listes modifiables par le garage (feuille « Paramètres » de l'Excel)."""
    LISTES = [("depenses", "Catégories de dépenses"), ("recettes", "Catégories de recettes")]
    liste = models.CharField(max_length=20, choices=LISTES)
    valeur = models.CharField(max_length=80)
    ordre = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["liste", "ordre", "valeur"]
        unique_together = [("liste", "valeur")]

    def __str__(self):
        return self.valeur

    @classmethod
    def valeurs(cls, liste):
        return list(cls.objects.filter(liste=liste).values_list("valeur", flat=True))

    @classmethod
    def ajouter(cls, liste, valeur):
        valeur = (valeur or "").strip()[:80]
        if valeur and not cls.objects.filter(liste=liste, valeur__iexact=valeur).exists():
            dernier = cls.objects.filter(liste=liste).order_by("-ordre").first()
            cls.objects.create(liste=liste, valeur=valeur, ordre=(dernier.ordre + 1) if dernier else 1)
        return valeur


class Paiement(models.Model):
    """Argent reçu (recette) ou payé (fournisseur). Feuilles « Recettes » et « Paiements » de l'Excel."""
    SENS = [("recu", "Reçu"), ("paye", "Payé")]
    date = models.DateTimeField(default=timezone.now)
    montant = montant()
    mode = models.CharField(max_length=10, choices=MODES, default="especes")
    libelle = models.CharField("Désignation / prestation", max_length=200)
    ordre = models.ForeignKey(OrdreReparation, null=True, blank=True, on_delete=models.PROTECT, related_name="paiements")
    client = models.ForeignKey(Client, null=True, blank=True, on_delete=models.PROTECT, related_name="paiements")
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    # Gestion financière (Excel du garage)
    sens = models.CharField(max_length=4, choices=SENS, default="recu")
    reference = models.CharField("Réf.", max_length=30, blank=True, default="", db_index=True)
    categorie = models.CharField("Catégorie", max_length=80, blank=True, default="")
    tiers = models.CharField("Client / fournisseur", max_length=150, blank=True, default="")
    document = models.CharField("N° OR / facture / référence", max_length=60, blank=True, default="")
    reference_paiement = models.CharField("N° transaction / reçu", max_length=80, blank=True, default="")
    observations = models.TextField(blank=True, default="")
    achat = models.ForeignKey("Achat", null=True, blank=True, on_delete=models.SET_NULL, related_name="paiements")
    facture = models.ForeignKey("Facture", null=True, blank=True, on_delete=models.SET_NULL, related_name="paiements")

    class Meta:
        ordering = ["-date"]

    def save(self, *a, **kw):
        if not self.reference:
            self.reference = prochain_numero(Paiement, "reference", "PAY" if self.sens == "paye" else "REC",
                                             timezone.localtime(self.date).year if self.date else timezone.localdate().year)
        super().save(*a, **kw)

    @property
    def compte(self):
        return compte_du_mode(self.mode)

    @property
    def nom_tiers(self):
        if self.tiers:
            return self.tiers
        if self.client_id:
            return self.client.nom
        if self.ordre_id:
            return self.ordre.client.nom
        if self.achat_id:
            return self.achat.fournisseur
        return ""

    @property
    def doc(self):
        if self.document:
            return self.document
        if self.ordre_id:
            return self.ordre.numero_facture or self.ordre.numero
        if self.facture_id:
            return self.facture.numero
        if self.achat_id:
            return self.achat.reference
        return ""


class Depense(models.Model):
    """Argent qui sort : avec facture (photo) ou sans facture (bon interne)."""
    CATEGORIES = [
        ("pieces", "Achat de pièces"), ("consommables", "Consommables / huile"), ("salaires", "Salaires"),
        ("transport", "Transport"), ("carburant", "Carburant"), ("electricite", "Électricité / eau"),
        ("internet", "Internet / téléphone"), ("loyer", "Loyer"), ("outillage", "Outillage"),
        ("entretien", "Entretien du garage"), ("frais", "Frais bancaires / mobile money"), ("divers", "Divers"),
    ]
    date = models.DateTimeField(default=timezone.now)
    montant = montant()
    categorie = models.CharField("Catégorie", max_length=80, default="Autres")   # liste modifiable (Paramètres)
    reference = models.CharField("Réf. dépense", max_length=30, blank=True, default="", db_index=True)
    reference_paiement = models.CharField("Référence paiement", max_length=80, blank=True, default="")
    observations = models.TextField(blank=True, default="")
    avec_facture = models.BooleanField("Avec facture", default=True)
    fournisseur = models.CharField("Fournisseur / bénéficiaire", max_length=150, blank=True)
    numero_document = models.CharField("N° de facture", max_length=60, blank=True)
    motif = models.CharField(max_length=250)
    mode = models.CharField(max_length=10, choices=MODES, default="especes")
    photo = models.ImageField("Photo de la facture", upload_to=chemin_photo, blank=True)
    ordre = models.ForeignKey(OrdreReparation, null=True, blank=True, on_delete=models.SET_NULL,
                              related_name="depenses", verbose_name="Réparation liée")
    numero_bon = models.CharField("N° bon interne", max_length=20, blank=True, editable=False)
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date"]

    def save(self, *a, **kw):
        if self.photo and not self.pk:
            self.photo = compresser_photo(self.photo)
        if not self.reference:
            self.reference = prochain_numero(Depense, "reference", "DEP",
                                             timezone.localtime(self.date).year if self.date else timezone.localdate().year)
        if not self.avec_facture and not self.numero_bon and settings.SYNCHRO:
            self.numero_bon = numero_en_attente()
        if not self.avec_facture and not self.numero_bon:
            annee = timezone.localdate().year
            n = Depense.objects.filter(numero_bon__startswith=f"BI{annee}-").count() + 1
            self.numero_bon = f"BI{annee}-{n:04d}"
        super().save(*a, **kw)


    def get_categorie_display(self):
        return self.categorie


class Achat(models.Model):
    """Achats et approvisionnements (feuille « Achats » de l'Excel)."""
    STATUTS = [("À payer", "À payer"), ("Partiellement payé", "Partiellement payé"), ("Payé", "Payé")]
    reference = models.CharField("Réf. achat", max_length=30, blank=True, default="", db_index=True)
    date = models.DateField(default=timezone.localdate)
    fournisseur = models.CharField(max_length=150)
    telephone = models.CharField("Téléphone", max_length=60, blank=True, default="")
    designation = models.CharField("Désignation / pièce", max_length=250)
    numero_facture = models.CharField("N° facture fournisseur", max_length=60, blank=True, default="")
    quantite = models.DecimalField("Quantité", max_digits=10, decimal_places=2, default=1)
    prix_unitaire = montant(verbose_name="Prix unitaire (Ar)")
    mode = models.CharField("Mode de paiement", max_length=10, choices=MODES, default="especes")
    statut_saisi = models.CharField("Statut paiement", max_length=20, choices=STATUTS, default="À payer",
                                    help_text="Utilisé tant qu'aucun paiement n'est enregistré pour cet achat.")
    observations = models.TextField(blank=True, default="")
    ordre = models.ForeignKey(OrdreReparation, null=True, blank=True, on_delete=models.SET_NULL, related_name="achats",
                              verbose_name="Pour la réparation")
    photo = models.ImageField("Photo de la facture", upload_to="achats/%Y/%m", blank=True)
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["-date", "-pk"]

    def __str__(self):
        return f"{self.reference} · {self.designation}"

    def save(self, *a, **kw):
        if self.photo and not self.pk:
            self.photo = compresser_photo(self.photo)
        if not self.reference:
            self.reference = prochain_numero(Achat, "reference", "ACH", (self.date or timezone.localdate()).year)
        super().save(*a, **kw)

    @property
    def total(self):
        return (self.quantite or 0) * (self.prix_unitaire or 0)

    @property
    def montant_paye(self):
        if self.pk and self.paiements.exists():
            return sum(p.montant for p in self.paiements.all())
        return {"Payé": self.total, "À payer": 0}.get(self.statut_saisi)     # None = partiel sans détail

    @property
    def statut(self):
        if self.pk and self.paiements.exists():
            paye = self.montant_paye
            return "Payé" if paye >= self.total else ("Partiellement payé" if paye > 0 else "À payer")
        return self.statut_saisi

    @property
    def reste(self):
        p = self.montant_paye
        return max(self.total - p, 0) if p is not None else None


class Facture(models.Model):
    """Registre des factures clients et fournisseurs (feuille « Factures » de l'Excel).
    Les factures des réparations (FAC-…) y apparaissent automatiquement, sans être recopiées ici."""
    TYPES = [("Client", "Client"), ("Fournisseur", "Fournisseur")]
    numero = models.CharField("N° facture", max_length=60)
    date_emission = models.DateField("Date émission", default=timezone.localdate)
    echeance = models.DateField("Échéance", null=True, blank=True)
    type = models.CharField(max_length=12, choices=TYPES, default="Fournisseur")
    tiers = models.CharField("Client / fournisseur", max_length=150)
    reference = models.CharField("N° OR / Réf. achat", max_length=60, blank=True, default="")
    montant_paye_saisi = montant(verbose_name="Montant payé (Ar)")      # (avant « montant », qui masque la fonction)
    montant = montant(verbose_name="Montant facture (Ar)")
    annulee = models.BooleanField("Annulée", default=False)
    observations = models.TextField(blank=True, default="")
    achat = models.ForeignKey(Achat, null=True, blank=True, on_delete=models.SET_NULL, related_name="factures")

    class Meta:
        ordering = ["-date_emission", "-pk"]

    def __str__(self):
        return self.numero

    @property
    def montant_paye(self):
        if self.pk and self.paiements.exists():
            return sum(p.montant for p in self.paiements.all())
        return self.montant_paye_saisi or 0

    @property
    def reste(self):
        return (self.montant or 0) - self.montant_paye

    @property
    def statut(self):
        if self.annulee:
            return "Annulée"
        return statut_facture(self.reste, self.montant_paye)

    @property
    def en_retard(self):
        return bool(self.echeance and self.echeance < timezone.localdate() and self.reste > 0 and not self.annulee)


def statut_facture(reste, paye):
    """Même règle que l'Excel : Payée si rien à payer, Partiellement payée si un acompte, sinon À payer."""
    return "Payée" if reste <= 0 else ("Partiellement payée" if paye > 0 else "À payer")


class MouvementCaisse(models.Model):
    """Mouvement d'espèces saisi à la main : solde initial, apport, retrait… (feuille « Caisse » de l'Excel).
    Les encaissements et dépenses en espèces sont ajoutés automatiquement au journal de caisse."""
    CATEGORIES = [("Encaissement", "Encaissement"), ("Apport", "Apport"), ("Retrait", "Retrait"), ("Autre", "Autre")]
    date = models.DateField(default=timezone.localdate)
    reference = models.CharField("Réf. mouvement", max_length=30, blank=True, default="", db_index=True)
    libelle = models.CharField("Libellé", max_length=200)
    categorie = models.CharField("Catégorie", max_length=15, choices=CATEGORIES, default="Apport")
    entree = montant(verbose_name="Entrée espèces (Ar)")
    sortie = montant(verbose_name="Sortie espèces (Ar)")
    piece = models.CharField("Pièce justificative", max_length=80, blank=True, default="")
    observations = models.TextField(blank=True, default="")
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        ordering = ["date", "pk"]

    def save(self, *a, **kw):
        if not self.reference:
            self.reference = prochain_numero(MouvementCaisse, "reference", "CAI", (self.date or timezone.localdate()).year)
        super().save(*a, **kw)


class Rappel(models.Model):
    """Client à contacter (entretien, véhicule prêt, devis, impayé…)."""
    STATUTS = [("a_faire", "À contacter"), ("contacte", "Contacté"), ("annule", "Annulé")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="rappels")
    vehicule = models.ForeignKey(Vehicule, null=True, blank=True, on_delete=models.CASCADE, related_name="rappels")
    motif = models.CharField(max_length=200)
    date_prevue = models.DateField("À contacter le")
    statut = models.CharField(max_length=10, choices=STATUTS, default="a_faire")
    note = models.CharField(max_length=250, blank=True)
    contacte_le = models.DateTimeField(null=True, blank=True)
    entretien = models.ForeignKey("Entretien", null=True, blank=True, on_delete=models.CASCADE, related_name="rappels")
    ordre = models.ForeignKey(OrdreReparation, null=True, blank=True, on_delete=models.CASCADE, related_name="rappels")

    class Meta:
        ordering = ["date_prevue"]

    @property
    def en_retard(self):
        return self.statut == "a_faire" and self.date_prevue < timezone.localdate()

    def message(self):
        veh = f" ({self.vehicule.marque} {self.vehicule.modele} {self.vehicule.immatriculation})" if self.vehicule else ""
        if self.client.langue == "mg":
            return f"Manao ahoana {self.client.nom}, garage CAR PLUS ity. {self.motif}{veh}. Misaotra!"
        return f"Bonjour {self.client.nom}, ici le garage CAR PLUS. {self.motif}{veh}. Merci !"


class ContactClient(models.Model):
    """Chaque tentative de contact : par quel moyen, et le résultat."""
    RESULTATS = [("joint", "Joint, d'accord"), ("message", "Message envoyé"), ("pas_repondu", "Pas de réponse"),
                 ("rappeler", "À rappeler"), ("refuse", "Ne souhaite pas"), ("faux_numero", "Numéro faux / injoignable")]
    client = models.ForeignKey(Client, on_delete=models.CASCADE, related_name="contacts")
    rappel = models.ForeignKey(Rappel, null=True, blank=True, on_delete=models.SET_NULL, related_name="contacts")
    canal = models.CharField(max_length=10, choices=Client.CANAUX)
    resultat = models.CharField("Résultat", max_length=12, choices=RESULTATS)
    note = models.CharField(max_length=250, blank=True)
    date = models.DateTimeField(auto_now_add=True)
    par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ["-date"]


class Journal(models.Model):
    """Historique de toutes les modifications (rien n'est effacé en silence)."""
    date = models.DateTimeField(auto_now_add=True)
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    objet = models.CharField(max_length=60)
    objet_id = models.PositiveIntegerField()
    champ = models.CharField(max_length=60)
    ancienne = models.TextField(blank=True)
    nouvelle = models.TextField(blank=True)

    class Meta:
        ordering = ["-date"]


class Parametres(models.Model):
    """Coordonnées du garage affichées sur les factures (une seule ligne)."""
    nom = models.CharField("Nom du garage", max_length=120, default="CAR SERVICE PLUS")
    slogan = models.CharField("Sous-titre", max_length=150, blank=True, default="GARAGE")
    phrase_pied = models.CharField("Phrase en bas des documents", max_length=150, blank=True,
                                   default="LA PASSION AU SERVICE DE VOTRE AUTO")
    gerant = models.CharField("Nom du gérant (signature)", max_length=120, blank=True)
    banque = models.CharField("Banque", max_length=60, blank=True)
    rib = models.CharField("RIB", max_length=60, blank=True)
    taux_tva = models.DecimalField("TVA (%)", max_digits=5, decimal_places=2, default=0,
                                   help_text="0 = pas de TVA sur les factures (« total net »)")
    delai_paiement = models.PositiveIntegerField("Délai de paiement des factures clients (jours)", default=0,
                                                 help_text="0 = payable à réception. Sert à calculer l'échéance.")
    prochain_numero_facture = models.PositiveIntegerField("Prochain numéro de facture", default=1,
                                                          help_text="Ex. : 18 pour continuer après FAC-000017")
    adresse = models.CharField(max_length=250, blank=True)
    telephone = models.CharField("Téléphone", max_length=60, blank=True)
    email = models.EmailField(blank=True)
    nif = models.CharField("NIF", max_length=40, blank=True)
    stat = models.CharField("STAT", max_length=40, blank=True)
    pied_facture = models.TextField("Mention supplémentaire sur la facture (facultatif)", blank=True, default="")
    mois_entretien = models.PositiveIntegerField("Rappel d'entretien après (mois)", default=6)
    alerte_jours = models.PositiveIntegerField("Prévenir … jours avant l'échéance d'un entretien", default=15)
    alerte_km = models.PositiveIntegerField("Prévenir … km avant l'échéance d'un entretien", default=1000)
    jours_retard = models.PositiveIntegerField("Réparation en retard après … jours à l'atelier", default=7)
    mois_inactif = models.PositiveIntegerField("Client inactif après … mois sans visite", default=6)

    class Meta:
        verbose_name = "Paramètres du garage"
        verbose_name_plural = "Paramètres du garage"

    def __str__(self):
        return self.nom

    @classmethod
    def get(cls):
        return cls.objects.first() or cls.objects.create()
