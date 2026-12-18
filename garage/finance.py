"""Gestion financière — reprend le classeur Excel du garage « CAR SERVICE PLUS Gestion Financière »
(feuilles Tableau de bord, Achats, Recettes, Dépenses, Factures, Paiements, Caisse, Paramètres), en mieux :
- une seule saisie : un achat payé crée son paiement, un encaissement en espèces arrive dans la caisse, etc. ;
- les montants, restes, statuts et soldes sont calculés comme dans l'Excel ;
- filtres par période, comptes (Caisse / Banque / Mobile Money), factures en retard.
"""
import datetime as dt
from decimal import Decimal

from django import forms
from django.contrib import messages
from django.db.models import DecimalField, ExpressionWrapper, F, Sum
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from .models import (MODES, Achat, Depense, Facture, Journal, ListeChoix, MouvementCaisse, OrdreReparation, Paiement,
                     compte_du_mode, statut_facture)
from .roles import CAISSE, PATRON, exige

ARGENT = (PATRON, CAISSE)
ZERO = Decimal(0)
DATE = forms.DateInput(attrs={"type": "date"}, format="%Y-%m-%d")
NOTE = forms.Textarea(attrs={"rows": 2})


def _somme(qs, champ="montant"):
    return qs.aggregate(s=Sum(champ))["s"] or ZERO


def _total_achats(qs):
    return qs.aggregate(s=Sum(ExpressionWrapper(F("quantite") * F("prix_unitaire"),
                                                output_field=DecimalField(max_digits=18, decimal_places=2))))["s"] or ZERO


def _jour(date_ou_dt):
    if isinstance(date_ou_dt, dt.datetime):
        return timezone.localtime(date_ou_dt).date() if timezone.is_aware(date_ou_dt) else date_ou_dt.date()
    return date_ou_dt


def _moment(d):
    """Date choisie dans un formulaire → date + heure actuelle (pour les champs date-heure)."""
    if isinstance(d, dt.datetime):
        return d
    maintenant = timezone.localtime()
    if d == maintenant.date():
        return maintenant
    return timezone.make_aware(dt.datetime.combine(d, dt.time(12, 0)))


# ---------------------------------------------------------------- période (comme la page Caisse, plus « Tout »)
PERIODES = [("tout", "Tout"), ("jour", "Jour"), ("semaine", "Semaine"), ("mois", "Mois"), ("annee", "Année")]


def periode_de(request, defaut="tout"):
    from .views import _periode
    p = request.GET.get("periode", defaut)
    if p == "tout":
        return {"periode": "tout", "debut": None, "fin": None, "libelle": "Depuis le début (comme l'Excel : cumul de toutes les lignes)",
                "prec": None, "suiv": None, "d0": None, "d1": None}
    periode, debut, fin, d0, d1, prec, suiv, libelle = _periode(request)
    return {"periode": periode, "debut": debut, "fin": fin, "libelle": libelle, "prec": prec, "suiv": suiv, "d0": d0, "d1": d1}


def _filtrer(qs, per, champ="date", date_seule=False):
    if per["periode"] == "tout":
        return qs
    if date_seule:
        return qs.filter(**{champ + "__gte": per["debut"], champ + "__lt": per["fin"]})
    return qs.filter(**{champ + "__gte": per["d0"], champ + "__lt": per["d1"]})


# ---------------------------------------------------------------- factures : celles des réparations + le registre
class LigneFacture:
    """Une ligne de la feuille « Factures » : facture d'une réparation (FAC-…) ou du registre."""

    def __init__(self, numero, date, echeance, type_, tiers, reference, montant, paye, observations="", lien=None,
                 annulee=False, objet=None):
        self.numero, self.date, self.echeance, self.type, self.tiers = numero, date, echeance, type_, tiers
        self.reference, self.montant, self.paye, self.observations, self.lien = reference, montant or ZERO, paye or ZERO, observations, lien
        self.annulee, self.objet = annulee, objet
        self.reste = self.montant - self.paye
        self.statut = "Annulée" if annulee else statut_facture(self.reste, self.paye)
        self.en_retard = bool(echeance and echeance < timezone.localdate() and self.reste > 0 and not annulee)


def toutes_les_factures():
    lignes = []
    for o in (OrdreReparation.objects.exclude(numero_facture="").select_related("client", "vehicule")
              .prefetch_related("lignes", "paiements")):
        lignes.append(LigneFacture(o.numero_facture, o.date_facture, o.echeance, "Client", o.client.nom, o.numero,
                                   o.total, sum((p.montant for p in o.paiements.all() if p.sens == "recu"), ZERO),
                                   f"{o.vehicule.marque} {o.vehicule.modele} {o.vehicule.immatriculation}",
                                   lien=reverse("ordre_detail", args=[o.pk]), annulee=(o.statut == "annule"), objet=o))
    for f in Facture.objects.prefetch_related("paiements"):
        lignes.append(LigneFacture(f.numero, f.date_emission, f.echeance, f.type, f.tiers, f.reference, f.montant,
                                   f.montant_paye, f.observations, lien=reverse("finance_facture", args=[f.pk]),
                                   annulee=f.annulee, objet=f))
    lignes.sort(key=lambda l: (l.date or dt.date.min), reverse=True)
    return lignes


# ---------------------------------------------------------------- caisse espèces (feuille « Caisse »)
class LigneCaisse:
    def __init__(self, date, reference, libelle, categorie, entree, sortie, piece="", observations="", lien=None, tri=0):
        self.date, self.reference, self.libelle, self.categorie = date, reference, libelle, categorie
        self.entree, self.sortie, self.piece, self.observations, self.lien, self.tri = entree or ZERO, sortie or ZERO, piece, observations, lien, tri
        self.solde = ZERO


def journal_caisse():
    """Tous les mouvements d'espèces, du plus ancien au plus récent, avec le solde courant (colonne G de l'Excel)."""
    lignes = []
    for m in MouvementCaisse.objects.all():
        lignes.append(LigneCaisse(m.date, m.reference, m.libelle, m.categorie, m.entree, m.sortie, m.piece, m.observations,
                                  lien=reverse("finance_mouvement", args=[m.pk]), tri=(0 if "initial" in m.libelle.lower() else 1)))
    for p in Paiement.objects.filter(mode="especes").select_related("ordre", "client", "achat"):
        if p.sens == "recu":
            lignes.append(LigneCaisse(_jour(p.date), p.reference, p.libelle + (f" — {p.nom_tiers}" if p.nom_tiers else ""),
                                      "Encaissement", p.montant, ZERO, p.doc, p.observations,
                                      lien=reverse("ordre_detail", args=[p.ordre_id]) if p.ordre_id else None, tri=2))
        else:
            lignes.append(LigneCaisse(_jour(p.date), p.reference, (p.libelle or "Paiement fournisseur") + (f" — {p.nom_tiers}" if p.nom_tiers else ""),
                                      "Autre", ZERO, p.montant, p.doc, p.observations, tri=3))
    for d in Depense.objects.filter(mode="especes"):
        lignes.append(LigneCaisse(_jour(d.date), d.reference, d.motif + (f" — {d.fournisseur}" if d.fournisseur else ""),
                                  "Autre", ZERO, d.montant, d.numero_document or d.numero_bon, d.observations,
                                  lien=reverse("depense_detail", args=[d.pk]), tri=3))
    lignes.sort(key=lambda l: (l.date, l.tri, l.reference))
    solde = ZERO
    for l in lignes:
        solde += l.entree - l.sortie
        l.solde = solde
    return lignes


def solde_caisse():
    j = journal_caisse()
    return j[-1].solde if j else ZERO


def soldes_comptes():
    """Mouvements par compte (Caisse / Banque / Mobile Money), comme la colonne « Compte / caisse » de l'Excel."""
    res = {"Caisse": ZERO, "Banque": ZERO, "Mobile Money": ZERO}
    for r in Paiement.objects.values("mode", "sens").annotate(s=Sum("montant")):
        res[compte_du_mode(r["mode"])] += r["s"] if r["sens"] == "recu" else -r["s"]
    for r in Depense.objects.values("mode").annotate(s=Sum("montant")):
        res[compte_du_mode(r["mode"])] -= r["s"]
    m = MouvementCaisse.objects.aggregate(e=Sum("entree"), s=Sum("sortie"))
    res["Caisse"] += (m["e"] or ZERO) - (m["s"] or ZERO)
    return res


# ---------------------------------------------------------------- tableau de bord financier
def indicateurs(per):
    recettes = _somme(_filtrer(Paiement.objects.filter(sens="recu"), per))
    depenses = _somme(_filtrer(Depense.objects.all(), per))
    achats = _total_achats(_filtrer(Achat.objects.all(), per, date_seule=True))
    payes = _somme(_filtrer(Paiement.objects.filter(sens="paye"), per))
    factures = toutes_les_factures()
    a_recevoir = sum((f.reste for f in factures if f.type == "Client" and not f.annulee and f.reste > 0), ZERO)
    a_payer = sum((f.reste for f in factures if f.type == "Fournisseur" and not f.annulee and f.reste > 0), ZERO)
    achats_non_factures = sum((a.reste or ZERO for a in Achat.objects.prefetch_related("paiements", "factures")
                               if not a.factures.exists() and (a.reste or 0) > 0), ZERO)
    return {
        "recettes": recettes, "depenses": depenses, "achats": achats, "solde_net": recettes - depenses,
        "resultat": recettes - depenses - achats, "a_recevoir": a_recevoir, "a_payer": a_payer,
        "achats_a_payer": achats_non_factures, "caisse": solde_caisse(), "recus": recettes, "payes": payes,
        "retards": [f for f in factures if f.en_retard], "comptes": soldes_comptes(),
    }


@exige(*ARGENT)
def tableau(request):
    per = periode_de(request)
    return render(request, "garage/finance_tableau.html", {"per": per, "periodes": PERIODES, "k": indicateurs(per),
                                                          "date_ref": request.GET.get("date", "")})


# ---------------------------------------------------------------- Achats
class AchatForm(forms.ModelForm):
    acompte = forms.DecimalField(label="Montant déjà payé (Ar)", required=False, min_value=0, decimal_places=0, max_digits=14,
                                 help_text="Seulement si « Partiellement payé ».")

    class Meta:
        model = Achat
        fields = ["date", "fournisseur", "telephone", "designation", "numero_facture", "quantite", "prix_unitaire", "mode",
                  "statut_saisi", "acompte", "ordre", "photo", "observations"]
        widgets = {"date": DATE, "observations": NOTE}
        labels = {"statut_saisi": "Statut paiement"}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["ordre"].queryset = OrdreReparation.objects.exclude(statut__in=["livre", "annule"]).select_related("vehicule")
        self.fields["ordre"].required = False
        if self.instance.pk:                      # après la création, le statut vient des paiements enregistrés
            del self.fields["acompte"]
            if self.instance.paiements.exists():
                del self.fields["statut_saisi"]

    def clean(self):
        d = super().clean()
        if d.get("statut_saisi") == "Partiellement payé" and "acompte" in self.fields and not d.get("acompte"):
            self.add_error("acompte", "Indiquez combien a déjà été payé.")
        return d


def _payer_achat(achat, montant, mode, date, user, ref=""):
    return Paiement.objects.create(sens="paye", montant=montant, mode=mode, date=_moment(date), achat=achat, tiers=achat.fournisseur,
                                   document=achat.numero_facture or achat.reference, reference_paiement=ref,
                                   libelle=f"Paiement achat {achat.reference} — {achat.designation}"[:200], par=user)


@exige(*ARGENT)
def achats(request):
    qs = Achat.objects.prefetch_related("paiements").select_related("ordre")
    per = periode_de(request)
    qs = _filtrer(qs, per, date_seule=True)
    q = request.GET.get("q", "").strip()
    if q:
        from django.db.models import Q
        qs = qs.filter(Q(fournisseur__icontains=q) | Q(designation__icontains=q) | Q(numero_facture__icontains=q) | Q(reference__icontains=q))
    liste = list(qs[:500])
    statut = request.GET.get("statut", "")
    if statut:
        liste = [a for a in liste if a.statut == statut]
    return render(request, "garage/finance_achats.html", {
        "achats": liste, "total": sum((a.total for a in liste), ZERO), "reste": sum((a.reste or ZERO for a in liste), ZERO),
        "per": per, "periodes": PERIODES, "q": q, "statut": statut, "statuts": [s for s, _ in Achat.STATUTS],
        "date_ref": request.GET.get("date", "")})


@exige(*ARGENT)
def achat_form(request, pk=None):
    achat = get_object_or_404(Achat, pk=pk) if pk else None
    form = AchatForm(request.POST or None, request.FILES or None, instance=achat,
                     initial=None if achat else {"ordre": request.GET.get("ordre")})
    if request.method == "POST" and form.is_valid():
        nouveau = achat is None
        a = form.save(commit=False)
        if nouveau:
            a.par = request.user
        a.save()
        if nouveau:
            if a.statut_saisi == "Payé" and a.total > 0:
                _payer_achat(a, a.total, a.mode, a.date, request.user)
            elif a.statut_saisi == "Partiellement payé" and form.cleaned_data.get("acompte"):
                _payer_achat(a, form.cleaned_data["acompte"], a.mode, a.date, request.user)
        Journal.objects.create(utilisateur=request.user, objet="achat", objet_id=a.pk, champ="création" if nouveau else "modification",
                               nouvelle=f"{a.reference} {a.designation} {a.total}")
        messages.success(request, f"Achat {a.reference} enregistré.")
        return redirect("finance_achat", pk=a.pk)
    return render(request, "garage/finance_achat.html", {"achat": achat, "form": form, "modes": MODES})


@exige(*ARGENT)
def achat_detail(request, pk):
    a = get_object_or_404(Achat, pk=pk)
    if request.method == "POST" and request.POST.get("action") == "payer":
        try:
            montant = Decimal(request.POST.get("montant") or "0")
        except Exception:
            montant = ZERO
        if montant <= 0:
            messages.error(request, "Indiquez un montant.")
        else:
            date = dt.date.fromisoformat(request.POST.get("date") or timezone.localdate().isoformat())
            if not a.paiements.exists() and a.statut_saisi == "Partiellement payé":
                pass   # l'acompte saisi au départ n'était pas détaillé : le paiement s'ajoute
            _payer_achat(a, montant, request.POST.get("mode") or a.mode, date, request.user, request.POST.get("reference", ""))
            messages.success(request, "Paiement enregistré.")
        return redirect("finance_achat", pk=a.pk)
    form = AchatForm(instance=a)
    return render(request, "garage/finance_achat.html", {"achat": a, "form": form, "modes": MODES, "aujourdhui": timezone.localdate()})


# ---------------------------------------------------------------- Recettes et paiements (feuilles « Recettes » et « Paiements »)
class RecetteForm(forms.ModelForm):
    date_jour = forms.DateField(label="Date", widget=DATE, initial=timezone.localdate)

    class Meta:
        model = Paiement
        fields = ["tiers", "document", "libelle", "categorie", "mode", "montant", "reference_paiement", "observations"]
        widgets = {"observations": NOTE}
        labels = {"tiers": "Client", "montant": "Montant encaissé (Ar)", "reference_paiement": "Référence paiement"}

    field_order = ["date_jour", "tiers", "document", "libelle", "categorie", "mode", "montant", "reference_paiement", "observations"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        cats = ListeChoix.valeurs("recettes")
        if self.instance.categorie and self.instance.categorie not in cats:
            cats.append(self.instance.categorie)
        self.fields["categorie"].widget = forms.Select(choices=[("", "—")] + [(c, c) for c in cats])
        if self.instance.pk:
            self.fields["date_jour"].initial = _jour(self.instance.date)


class PaiementSortantForm(forms.ModelForm):
    date_jour = forms.DateField(label="Date", widget=DATE, initial=timezone.localdate)

    class Meta:
        model = Paiement
        fields = ["tiers", "document", "achat", "facture", "libelle", "mode", "montant", "reference_paiement", "observations"]
        widgets = {"observations": NOTE}
        labels = {"tiers": "Fournisseur", "achat": "Achat payé (facultatif)", "facture": "Facture fournisseur payée (facultatif)",
                  "libelle": "Désignation", "montant": "Montant (Ar)"}

    field_order = ["date_jour", "tiers", "document", "achat", "facture", "libelle", "mode", "montant", "reference_paiement", "observations"]

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["achat"].queryset = Achat.objects.all()[:300]
        self.fields["facture"].queryset = Facture.objects.filter(type="Fournisseur", annulee=False)
        self.fields["libelle"].required = False
        if self.instance.pk:
            self.fields["date_jour"].initial = _jour(self.instance.date)


def _lier_document(p):
    """N° OR / facture tapé → on relie le paiement à la réparation, à la facture ou à l'achat correspondant."""
    doc = (p.document or "").strip()
    if not doc:
        return
    o = OrdreReparation.objects.filter(numero_facture__iexact=doc).first() or OrdreReparation.objects.filter(numero__iexact=doc).first()
    if o and p.sens == "recu" and not p.ordre_id:
        p.ordre, p.client = o, o.client
        return
    f = Facture.objects.filter(numero__iexact=doc).first()
    if f and not p.facture_id:
        p.facture = f
        return
    a = Achat.objects.filter(reference__iexact=doc).first() or Achat.objects.filter(numero_facture__iexact=doc).first()
    if a and p.sens == "paye" and not p.achat_id:
        p.achat = a


@exige(*ARGENT)
def recettes(request):
    per = periode_de(request)
    qs = _filtrer(Paiement.objects.filter(sens="recu").select_related("ordre", "client", "facture"), per)
    cat = request.GET.get("categorie", "")
    if cat:
        qs = qs.filter(categorie=cat)
    return render(request, "garage/finance_recettes.html", {
        "recettes": qs.order_by("-date", "-pk")[:500], "total": _somme(qs), "per": per, "periodes": PERIODES,
        "categories": ListeChoix.valeurs("recettes"), "categorie": cat, "date_ref": request.GET.get("date", ""),
        "par_cat": qs.values("categorie").annotate(s=Sum("montant")).order_by("-s")})


@exige(*ARGENT)
def paiement_form(request, sens, pk=None):
    p = get_object_or_404(Paiement, pk=pk, sens=sens) if pk else None
    Form = RecetteForm if sens == "recu" else PaiementSortantForm
    init = {}
    if not p and request.GET.get("achat"):
        a = Achat.objects.filter(pk=request.GET["achat"]).first()
        if a:
            init = {"achat": a.pk, "tiers": a.fournisseur, "document": a.numero_facture or a.reference, "mode": a.mode, "montant": a.reste}
    if not p and request.GET.get("facture"):
        f = Facture.objects.filter(pk=request.GET["facture"]).first()
        if f:
            init = {"facture": f.pk, "tiers": f.tiers, "document": f.numero, "montant": f.reste}
    form = Form(request.POST or None, instance=p, initial=init)
    if request.method == "POST" and form.is_valid():
        obj = form.save(commit=False)
        obj.sens = sens
        obj.date = _moment(form.cleaned_data["date_jour"]) if not (p and _jour(p.date) == form.cleaned_data["date_jour"]) else p.date
        if not obj.libelle:
            obj.libelle = "Paiement fournisseur" if sens == "paye" else "Recette"
        if not p:
            obj.par = request.user
        _lier_document(obj)
        obj.save()
        messages.success(request, ("Recette" if sens == "recu" else "Paiement") + f" {obj.reference} enregistré(e).")
        return redirect("finance_recettes" if sens == "recu" else "finance_paiements")
    titre = ("Modifier la recette " if p else "Nouvelle recette") if sens == "recu" else ("Modifier le paiement " if p else "Nouveau paiement à un fournisseur")
    return render(request, "garage/finance_saisie.html", {"form": form, "titre": titre + (p.reference if p else ""), "objet": p,
                                                          "retour": "finance_recettes" if sens == "recu" else "finance_paiements"})


@exige(*ARGENT)
def paiements(request):
    per = periode_de(request)
    qs = _filtrer(Paiement.objects.select_related("ordre", "client", "achat", "facture"), per)
    sens, compte = request.GET.get("sens", ""), request.GET.get("compte", "")
    if sens in ("recu", "paye"):
        qs = qs.filter(sens=sens)
    liste = list(qs.order_by("-date", "-pk")[:600])
    if compte:
        liste = [p for p in liste if p.compte == compte]
    return render(request, "garage/finance_paiements.html", {
        "paiements": liste, "per": per, "periodes": PERIODES, "sens": sens, "compte": compte, "date_ref": request.GET.get("date", ""),
        "total_recu": sum((p.montant for p in liste if p.sens == "recu"), ZERO),
        "total_paye": sum((p.montant for p in liste if p.sens == "paye"), ZERO)})


# ---------------------------------------------------------------- Factures (registre)
class FactureForm(forms.ModelForm):
    class Meta:
        model = Facture
        fields = ["type", "numero", "date_emission", "echeance", "tiers", "reference", "montant", "montant_paye_saisi", "annulee",
                  "observations", "achat"]
        widgets = {"date_emission": DATE, "echeance": DATE, "observations": NOTE}
        labels = {"montant_paye_saisi": "Montant déjà payé (Ar)", "achat": "Achat lié (facultatif)"}
        help_texts = {"montant_paye_saisi": "Laissez 0 si vous enregistrez les paiements un par un (bouton « Enregistrer un paiement »)."}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fields["achat"].queryset = Achat.objects.all()[:300]
        self.fields["achat"].required = False
        self.fields["montant_paye_saisi"].required = False

    def clean_montant_paye_saisi(self):
        return self.cleaned_data.get("montant_paye_saisi") or 0


@exige(*ARGENT)
def factures(request):
    lignes = toutes_les_factures()
    t, st = request.GET.get("type", ""), request.GET.get("statut", "")
    if t in ("Client", "Fournisseur"):
        lignes = [l for l in lignes if l.type == t]
    if st == "retard":
        lignes = [l for l in lignes if l.en_retard]
    elif st:
        lignes = [l for l in lignes if l.statut == st]
    return render(request, "garage/finance_factures.html", {
        "factures": lignes, "type": t, "statut": st,
        "a_recevoir": sum((l.reste for l in lignes if l.type == "Client" and not l.annulee and l.reste > 0), ZERO),
        "a_payer": sum((l.reste for l in lignes if l.type == "Fournisseur" and not l.annulee and l.reste > 0), ZERO),
        "statuts": ["À payer", "Partiellement payée", "Payée", "Annulée"]})


@exige(*ARGENT)
def facture_form(request, pk=None):
    f = get_object_or_404(Facture, pk=pk) if pk else None
    form = FactureForm(request.POST or None, instance=f, initial=None if f else {"type": request.GET.get("type", "Fournisseur")})
    if request.method == "POST" and form.is_valid():
        f = form.save()
        messages.success(request, f"Facture {f.numero} enregistrée.")
        return redirect("finance_facture", pk=f.pk)
    paiements_f = f.paiements.all() if f else []
    return render(request, "garage/finance_facture.html", {"facture": f, "form": form, "paiements": paiements_f})


# ---------------------------------------------------------------- Caisse espèces (feuille « Caisse »)
class MouvementForm(forms.ModelForm):
    class Meta:
        model = MouvementCaisse
        fields = ["date", "libelle", "categorie", "entree", "sortie", "piece", "observations"]
        widgets = {"date": DATE, "observations": NOTE}

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        for f in ("entree", "sortie"):          # une case laissée vide = 0
            self.fields[f].required = False

    def clean_entree(self):
        return self.cleaned_data.get("entree") or 0

    def clean_sortie(self):
        return self.cleaned_data.get("sortie") or 0

    def clean(self):
        d = super().clean()
        if not (d.get("entree") or d.get("sortie")):
            raise forms.ValidationError("Indiquez une entrée ou une sortie d'espèces.")
        return d


@exige(*ARGENT)
def caisse_especes(request):
    form = MouvementForm(request.POST or None, initial={"date": timezone.localdate()})
    if request.method == "POST" and form.is_valid():
        m = form.save(commit=False)
        m.par = request.user
        m.save()
        messages.success(request, f"Mouvement {m.reference} enregistré.")
        return redirect("finance_caisse")
    per = periode_de(request, defaut="mois")
    tout = journal_caisse()
    if per["periode"] == "tout":
        lignes, report = tout, ZERO
    else:
        avant = [l for l in tout if l.date < per["debut"]]
        report = avant[-1].solde if avant else ZERO
        lignes = [l for l in tout if per["debut"] <= l.date < per["fin"]]
    return render(request, "garage/finance_caisse.html", {
        "form": form, "lignes": list(reversed(lignes)), "report": report, "per": per, "periodes": PERIODES,
        "solde": tout[-1].solde if tout else ZERO, "entrees": sum((l.entree for l in lignes), ZERO),
        "sorties": sum((l.sortie for l in lignes), ZERO), "vide": not tout, "date_ref": request.GET.get("date", "")})


@exige(*ARGENT)
def mouvement(request, pk):
    m = get_object_or_404(MouvementCaisse, pk=pk)
    if request.method == "POST" and request.POST.get("action") == "supprimer":
        m.delete()
        messages.success(request, "Mouvement supprimé.")
        return redirect("finance_caisse")
    form = MouvementForm(request.POST or None, instance=m)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Mouvement modifié.")
        return redirect("finance_caisse")
    return render(request, "garage/finance_saisie.html", {"form": form, "titre": f"Mouvement de caisse {m.reference}", "objet": m,
                                                          "retour": "finance_caisse", "supprimable": True})


# ---------------------------------------------------------------- listes modifiables (feuille « Paramètres »)
@exige(PATRON)
def listes(request):
    if request.method == "POST":
        liste, action = request.POST.get("liste"), request.POST.get("action")
        if liste in dict(ListeChoix.LISTES):
            if action == "ajouter":
                v = ListeChoix.ajouter(liste, request.POST.get("valeur"))
                if v:
                    messages.success(request, f"« {v} » ajouté.")
            elif action == "retirer":
                ListeChoix.objects.filter(liste=liste, pk=request.POST.get("pk")).delete()
                messages.success(request, "Retiré de la liste (les lignes déjà saisies gardent leur catégorie).")
        return redirect("finance_listes")
    return render(request, "garage/finance_listes.html", {
        "listes": [(code, nom, ListeChoix.objects.filter(liste=code)) for code, nom in ListeChoix.LISTES],
        "modes": [n for _, n in MODES], "statuts": ["À payer", "Partiellement payée", "Payée", "Annulée"]})
