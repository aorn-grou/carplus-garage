"""Classeur Excel « CAR SERVICE PLUS — Gestion financière » : export et import.

Export : on part du classeur du garage lui-même (garage/modeles/gestion_financiere.xlsx) et on remplit ses feuilles.
Formules, tableaux, listes déroulantes et tableau de bord restent ceux de l'Excel : il s'ouvre et se calcule comme avant,
avec en plus des dates au format jour/mois/année et des tableaux agrandis s'il y a plus de 300 lignes.

Import : le classeur est reconnu tout seul (par ses feuilles). Chaque ligne est ajoutée une seule fois :
- ligne avec une référence du logiciel (REC-, PAY-, DEP-, ACH-, CAI-…) → la fiche existante est mise à jour ;
- ligne sans référence → ajoutée, sauf si la même (date, montant, nom) existe déjà ;
- une même somme saisie dans plusieurs feuilles (Recettes, Paiements « Reçu », Caisse « Encaissement ») n'est comptée qu'une fois.
"""
import io
import re
from copy import copy
from datetime import date
from decimal import Decimal
from pathlib import Path

from django.db import transaction
from django.utils import timezone

from .classeur import _cle, _date, _dt, _feuille, _nombre, _telephone, _txt, _vide

MODELE = Path(__file__).resolve().parent / "modeles" / "gestion_financiere.xlsx"
PREMIERE = 5            # 1re ligne de données (ligne 4 = titres)
FIN_MODELE = 304        # dernière ligne des tableaux de l'Excel
FEUILLES_FINANCE = ("Recettes", "Achats", "Dépenses", "Factures", "Paiements", "Caisse")
FORMAT_DATE = "dd/mm/yyyy"
ZERO = Decimal(0)


def est_classeur_finance(wb):
    """Vrai si c'est le classeur de gestion financière (au moins 3 de ses feuilles avec les bons titres)."""
    trouve = 0
    for nom in FEUILLES_FINANCE:
        ws = _feuille(wb, nom)
        if ws is not None and _titres(ws):
            trouve += 1
    return trouve >= 3


def _titres(ws):
    """Ligne des titres (ligne 4 dans l'Excel, mais on la cherche dans les 8 premières lignes au cas où)."""
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=8, values_only=True), start=1):
        cles = [_cle(v) for v in row]
        if sum(1 for c in cles if c) >= 4 and any(c.startswith(("date", "ref", "n facture")) for c in cles):
            return i, cles
    return None


def _lignes(ws):
    t = _titres(ws)
    if not t:
        return []
    ligne_titres, cles = t
    out = []
    for n, row in enumerate(ws.iter_rows(min_row=ligne_titres + 1, values_only=True), start=ligne_titres + 1):
        d = {c: v for c, v in zip(cles, row) if c}
        if any(not _vide(v) for v in d.values()):
            d["_ligne"] = n
            out.append(d)
    return out


def _val(d, *debuts):
    """Valeur de la 1re colonne dont le titre commence par l'un des mots donnés (titres sans accents)."""
    for deb in debuts:
        for k, v in d.items():
            if k != "_ligne" and k.startswith(deb):
                return v
    return None


# ------------------------------------------------------------------ correspondances libellés Excel ↔ logiciel
def mode_depuis(texte, defaut="especes"):
    t = _cle(texte)
    if not t:
        return defaut
    for mots, code in ((("espece", "cash", "liquide"), "especes"), (("mobile", "mvola", "orange money", "airtel"), "mobile"),
                       (("virement",), "virement"), (("cheque",), "cheque"), (("carte",), "carte"), (("banque",), "banque")):
        if any(m in t for m in mots):
            return code
    return defaut


def _libelle_mode(code):
    from .models import MODES
    return dict(MODES).get(code, code)


def _statut_achat(texte):
    t = _cle(texte)
    if t.startswith("paye"):
        return "Payé"
    if t.startswith("partiel"):
        return "Partiellement payé"
    return "À payer"


def _categorie_caisse(texte):
    t = _cle(texte)
    for c in ("Encaissement", "Apport", "Retrait"):
        if t.startswith(_cle(c)):
            return c
    return "Autre"


def _une_ligne(v, n=200):
    return _txt(v)[:n]


# ================================================================== EXPORT
def exporter_finance():
    from openpyxl import load_workbook
    from .finance import journal_caisse, toutes_les_factures
    from .models import Achat, Depense, ListeChoix, MODES, Paiement

    wb = load_workbook(MODELE)
    ref_modes = _ecrire_liste(wb, "A", [n for _, n in MODES])
    ref_dep = _ecrire_liste(wb, "E", ListeChoix.valeurs("depenses"))
    ref_rec = _ecrire_liste(wb, "G", ListeChoix.valeurs("recettes"))
    listes = {"Paramètres!$A$5:$A$9": ref_modes, "Paramètres!$E$5:$E$13": ref_dep, "Paramètres!$G$5:$G$9": ref_rec}

    def jour(x):
        if hasattr(x, "hour"):
            return timezone.localtime(x).date() if timezone.is_aware(x) else x.date()
        return x

    lignes = {}
    lignes["Achats"] = [[a.reference, a.date, a.fournisseur, a.telephone, a.designation, a.numero_facture, float(a.quantite),
                         a.prix_unitaire, None, _libelle_mode(a.mode), a.statut, a.observations]
                        for a in Achat.objects.order_by("date", "pk").prefetch_related("paiements")]
    lignes["Recettes"] = [[p.reference, jour(p.date), p.nom_tiers, p.doc, p.libelle, p.categorie, _libelle_mode(p.mode), p.montant,
                           p.reference_paiement, p.observations]
                          for p in Paiement.objects.filter(sens="recu").order_by("date", "pk").select_related("ordre", "client", "facture", "achat")]
    lignes["Dépenses"] = [[d.reference, jour(d.date), d.fournisseur, d.categorie, d.motif, d.numero_document,
                           _libelle_mode(d.mode), d.montant, d.reference_paiement, d.observations]
                          for d in Depense.objects.order_by("date", "pk")]
    factures = sorted(toutes_les_factures(), key=lambda f: (f.date or date.min, f.numero))
    lignes["Factures"] = [[f.numero, f.date, f.echeance, f.type, f.tiers, f.reference, f.montant, f.paye, None,
                           "Annulée" if f.annulee else None, f.observations] for f in factures]
    lignes["Paiements"] = [[p.reference, jour(p.date), "Reçu" if p.sens == "recu" else "Payé", p.nom_tiers, p.doc, _libelle_mode(p.mode),
                            p.montant, p.compte, p.reference_paiement, p.observations]
                           for p in Paiement.objects.order_by("date", "pk").select_related("ordre", "client", "facture", "achat")]
    lignes["Caisse"] = [[l.date, l.reference, l.libelle, l.categorie, l.entree or None, l.sortie or None, None, l.piece, l.observations]
                        for l in journal_caisse()]

    dates = {"Achats": [2], "Recettes": [2], "Dépenses": [2], "Factures": [2, 3], "Paiements": [2], "Caisse": [1]}
    fin_max = FIN_MODELE
    for nom, rows in lignes.items():
        ws = wb[nom]
        fin = _preparer(ws, len(rows))
        fin_max = max(fin_max, fin)
        _valider(ws, fin, listes)
        for i, valeurs in enumerate(rows):
            r = PREMIERE + i
            for j, v in enumerate(valeurs, start=1):
                if v is None or v == "":
                    continue            # on garde la formule de l'Excel (montant, reste, statut, solde…)
                c = ws.cell(r, j)
                c.value = float(v) if isinstance(v, Decimal) else v
                if j in dates[nom]:
                    c.number_format = FORMAT_DATE
        for r in range(PREMIERE, fin + 1):          # dates au format jour/mois/année sur tout le tableau
            for j in dates[nom]:
                ws.cell(r, j).number_format = FORMAT_DATE
    if fin_max > FIN_MODELE:                      # tableau de bord : formules étendues aux lignes ajoutées
        tb = wb["Tableau de bord"]
        for row in tb.iter_rows():
            for c in row:
                if isinstance(c.value, str) and c.value.startswith("="):
                    c.value = re.sub(r"\$?([A-Z]{1,2})\$?%d\b" % FIN_MODELE, lambda m: f"{m.group(1)}{fin_max}", c.value)
    wb.active = 0
    out = io.BytesIO()
    wb.save(out)
    return out.getvalue()


def _ecrire_liste(wb, colonne, valeurs):
    """Écrit une liste de la feuille Paramètres (colonne A, E ou G, à partir de la ligne 5) ; renvoie sa plage."""
    ws = wb["Paramètres"]
    modele = ws[f"{colonne}5"]
    ancien_fin = 4
    while ws[f"{colonne}{ancien_fin + 1}"].value not in (None, ""):
        ancien_fin += 1
    for i in range(max(len(valeurs), ancien_fin - 4)):
        c = ws[f"{colonne}{5 + i}"]
        c.value = valeurs[i] if i < len(valeurs) else None
        if i < len(valeurs) and c.has_style is False:
            c._style = copy(modele._style)
    return f"Paramètres!${colonne}$5:${colonne}${4 + max(len(valeurs), 1)}"


def _preparer(ws, n):
    """Agrandit le tableau si besoin (formules et mise en forme recopiées) ; renvoie la dernière ligne."""
    fin = max(FIN_MODELE, PREMIERE + n - 1)
    if fin > FIN_MODELE:
        modele = [ws.cell(FIN_MODELE, j) for j in range(1, ws.max_column + 1)]
        for r in range(FIN_MODELE + 1, fin + 1):
            for c in modele:
                d = ws.cell(r, c.column)
                d._style = copy(c._style)
                if isinstance(c.value, str) and c.value.startswith("="):
                    d.value = re.sub(r"([A-Z]{1,2})(\d+)", lambda m: f"{m.group(1)}{int(m.group(2)) + r - FIN_MODELE}", c.value)
        for t in ws.tables.values():
            debut = t.ref.split(":")[0]
            col_fin = re.match(r"[A-Z]+", t.ref.split(":")[1]).group(0)
            t.ref = f"{debut}:{col_fin}{fin}"
            if t.autoFilter is not None:
                t.autoFilter.ref = t.ref
    return fin


def _valider(ws, fin, listes):
    for dv in ws.data_validations.dataValidation:
        if dv.formula1 in listes:
            dv.formula1 = listes[dv.formula1]
        if fin > FIN_MODELE:
            dv.sqref = " ".join(re.sub(r"(\D)%d$" % FIN_MODELE, lambda m: f"{m.group(1)}{fin}", str(r)) for r in dv.sqref.ranges)
    if fin > FIN_MODELE:
        for plage in list(ws.conditional_formatting._cf_rules):
            regles = ws.conditional_formatting._cf_rules.pop(plage)
            nouvelle = re.sub(r"(\D)%d\b" % FIN_MODELE, lambda m: f"{m.group(1)}{fin}", str(plage.sqref))
            for rg in regles:
                ws.conditional_formatting.add(nouvelle, rg)


# ================================================================== IMPORT
class _Compteur:
    def __init__(self):
        self.crees = self.maj = self.deja = 0


def importer_finance(wb, r, utilisateur=None):
    """Importe toutes les feuilles du classeur de gestion financière dans le logiciel (r = Rapport de classeur.py)."""
    with transaction.atomic():
        _listes(wb, r)
        achats = _achats(wb, r, utilisateur)
        _recettes(wb, r, utilisateur)
        _depenses(wb, r, utilisateur)
        _factures(wb, r, achats)
        _paiements(wb, r, utilisateur, achats)
        _caisse(wb, r, utilisateur)
    r.note("Gestion financière : les recettes et dépenses en espèces arrivent toutes seules dans la caisse du logiciel. "
           "Les lignes de la feuille Caisse qui les répétaient n'ont pas été recopiées, pour ne rien compter deux fois.")


def _rapporte(r, quoi, c):
    r.ajoute(quoi + (f" — {c.maj} mise(s) à jour" if c.maj else ""), c.crees, c.deja)


def _listes(wb, r):
    from .models import ListeChoix
    ws = _feuille(wb, "Paramètres", "Parametres")
    if ws is None:
        return
    t = _titres_parametres(ws)
    ajout = 0
    for liste in ("depenses", "recettes"):
        col = t.get(liste)
        if col is None:
            continue
        avant = set(ListeChoix.valeurs(liste))
        for (v,) in ws.iter_rows(min_row=t["ligne"] + 1, min_col=col, max_col=col, values_only=True):
            if not _vide(v) and _txt(v) not in avant:
                ListeChoix.ajouter(liste, _txt(v))
                ajout += 1
    if ajout:
        r.note(f"Paramètres : {ajout} catégorie(s) ajoutée(s) aux listes depuis l'Excel.")


def _titres_parametres(ws):
    res = {}
    for i, row in enumerate(ws.iter_rows(min_row=1, max_row=10, values_only=True), start=1):
        for j, v in enumerate(row, start=1):
            k = _cle(v)
            if "categories depenses" in k or k == "categorie depenses":
                res["depenses"], res["ligne"] = j, i
            elif "categories recettes" in k or k == "categorie recettes":
                res["recettes"], res["ligne"] = j, i
    return res


def _par_reference(modele, ref, champ="reference"):
    ref = _txt(ref)
    if not ref:
        return None
    return modele.objects.filter(**{champ + "__iexact": ref}).first()


def _achats(wb, r, utilisateur):
    from .models import Achat
    ws = _feuille(wb, "Achats")
    achats = {}
    if ws is None:
        return achats
    c = _Compteur()
    vus = {}
    for l in _lignes(ws):
        design = _une_ligne(_val(l, "designation"), 250)
        fournisseur = _une_ligne(_val(l, "fournisseur"), 150)
        qte = _nombre(_val(l, "quantite")) if not _vide(_val(l, "quantite")) else Decimal(1)
        pu = _nombre(_val(l, "prix unitaire"))
        total = _nombre(_val(l, "montant total"))
        if not pu and total:                # seulement le total : prix unitaire = total / quantité
            pu = (total / (qte or 1)).quantize(Decimal("1"))
        if not (design or fournisseur) or not (pu or total):
            continue
        d = _date(_val(l, "date"), timezone.localdate())
        champs = dict(date=d, fournisseur=fournisseur or "—", telephone=_telephone(_val(l, "telephone")), designation=design or "—",
                      numero_facture=_une_ligne(_val(l, "n facture"), 60), quantite=qte or 1, prix_unitaire=pu,
                      mode=mode_depuis(_val(l, "mode")), statut_saisi=_statut_achat(_val(l, "statut")),
                      observations=_txt(_val(l, "observation")))
        ref = _txt(_val(l, "ref"))
        a = _par_reference(Achat, ref)
        if a is None:
            cle = (d, champs["fournisseur"], champs["designation"], champs["quantite"] * pu)
            vus[cle] = vus.get(cle, 0) + 1
            existants = list(Achat.objects.filter(date=d, fournisseur=champs["fournisseur"], designation=champs["designation"],
                                                  prix_unitaire=pu, quantite=champs["quantite"]))
            if len(existants) >= vus[cle]:
                a = existants[vus[cle] - 1]
                c.deja += 1
            else:
                a = Achat(reference=ref[:30], par=utilisateur, **champs)
                a.save()
                c.crees += 1
        else:
            change = False
            for k, v in champs.items():
                if k == "statut_saisi" and a.paiements.exists():
                    continue
                if getattr(a, k) != v:
                    setattr(a, k, v)
                    change = True
            if change:
                a.save()
                c.maj += 1
            else:
                c.deja += 1
        achats[_cle(a.reference)] = a
        if a.numero_facture:
            achats.setdefault(_cle(a.numero_facture), a)
    _rapporte(r, "Achats", c)
    return achats


def _recettes(wb, r, utilisateur):
    from .models import ListeChoix, Paiement
    from .finance import _lier_document, _moment
    ws = _feuille(wb, "Recettes")
    if ws is None:
        return
    c = _Compteur()
    vus = {}
    for l in _lignes(ws):
        montant = _nombre(_val(l, "montant"))
        if not montant:
            continue
        d = _date(_val(l, "date"), timezone.localdate())
        cat = _une_ligne(_val(l, "categorie"), 80)
        if cat:
            ListeChoix.ajouter("recettes", cat)
        champs = dict(montant=montant, mode=mode_depuis(_val(l, "mode")), tiers=_une_ligne(_val(l, "client"), 150),
                      document=_une_ligne(_val(l, "n or"), 60), libelle=_une_ligne(_val(l, "designation")) or "Recette",
                      categorie=cat, reference_paiement=_une_ligne(_val(l, "reference paiement"), 80),
                      observations=_txt(_val(l, "observation")))
        _enregistrer_paiement(c, vus, "recu", _txt(_val(l, "ref")), d, champs, utilisateur)
    _rapporte(r, "Recettes", c)


def _enregistrer_paiement(c, vus, sens, ref, d, champs, utilisateur, extra=None, creation=None):
    """Crée ou met à jour un paiement ; renvoie l'objet. Doublon = même sens, jour, montant et nom (ou document)."""
    from .models import Paiement
    from .finance import _lier_document, _moment
    p = _par_reference(Paiement, ref) if ref else None
    if p is not None and p.sens != sens:
        p = None
    if p is None:
        qs = Paiement.objects.filter(sens=sens, date__date=d, montant=champs["montant"])
        nom = _cle(champs.get("tiers"))
        doc = _cle(champs.get("document"))
        candidats = [x for x in qs if (nom and _cle(x.nom_tiers) == nom) or (doc and _cle(x.doc) == doc)
                     or (not nom and not doc)]
        cle = (sens, d, champs["montant"], nom or doc)
        vus[cle] = vus.get(cle, 0) + 1
        if len(candidats) >= vus[cle]:
            p = candidats[vus[cle] - 1]
            change = False
            for k, v in champs.items():          # on complète ce qui manque (catégorie, n° de transaction…)
                if v and not getattr(p, k, None):
                    setattr(p, k, v)
                    change = True
            for k, v in (extra or {}).items():
                if v and not getattr(p, k + "_id", None):
                    setattr(p, k, v)
                    change = True
            if change:
                p.save()
                c.maj += 1
            else:
                c.deja += 1
            return p
        p = Paiement(sens=sens, date=_moment(d), par=utilisateur, reference=ref[:30] if ref else "", **{**(creation or {}), **champs})
        for k, v in (extra or {}).items():
            setattr(p, k, v)
        _lier_document(p)
        p.save()
        c.crees += 1
        return p
    change = False
    for k, v in champs.items():
        if getattr(p, k) != v and not (k in ("tiers", "document") and not v):
            setattr(p, k, v)
            change = True
    if timezone.localtime(p.date).date() != d:
        p.date = _moment(d)
        change = True
    if change:
        p.save()
        c.maj += 1
    else:
        c.deja += 1
    return p


def _depenses(wb, r, utilisateur):
    from .models import Depense, ListeChoix
    ws = _feuille(wb, "Dépenses", "Depenses")
    if ws is None:
        return
    c = _Compteur()
    vus = {}
    for l in _lignes(ws):
        montant = _nombre(_val(l, "montant"))
        if not montant:
            continue
        d = _date(_val(l, "date"), timezone.localdate())
        cat = _une_ligne(_val(l, "categorie"), 80) or "Autres"
        ListeChoix.ajouter("depenses", cat)
        champs = dict(montant=montant, motif=_une_ligne(_val(l, "description"), 250) or cat, categorie=cat,
                      fournisseur=_une_ligne(_val(l, "beneficiaire"), 150), numero_document=_une_ligne(_val(l, "n justificatif"), 60),
                      mode=mode_depuis(_val(l, "mode")), reference_paiement=_une_ligne(_val(l, "reference paiement"), 80),
                      observations=_txt(_val(l, "observation")))
        ref = _txt(_val(l, "ref"))
        dep = _par_reference(Depense, ref)
        if dep is None:
            cle = (d, montant, _cle(champs["motif"]))
            vus[cle] = vus.get(cle, 0) + 1
            existants = list(Depense.objects.filter(date__date=d, montant=montant, motif=champs["motif"]))
            if len(existants) >= vus[cle]:
                c.deja += 1
                continue
            dep = Depense(date=_dt(d), par=utilisateur, avec_facture=bool(champs.get("numero_document")), reference=ref[:30], **champs)
            dep.save()
            c.crees += 1
        else:
            change = False
            for k, v in champs.items():
                if getattr(dep, k) != v:
                    setattr(dep, k, v)
                    change = True
            if timezone.localtime(dep.date).date() != d:
                dep.date = _dt(d)
                change = True
            if change:
                dep.save()
                c.maj += 1
            else:
                c.deja += 1
    _rapporte(r, "Dépenses", c)


def _factures(wb, r, achats):
    from .models import Facture, OrdreReparation, Parametres
    ws = _feuille(wb, "Factures")
    if ws is None:
        return
    c = _Compteur()
    for l in _lignes(ws):
        numero = _une_ligne(_val(l, "n facture"), 60)
        montant = _nombre(_val(l, "montant facture"))
        if not numero or not montant:
            continue
        type_ = "Client" if _cle(_val(l, "type")).startswith("client") else "Fournisseur"
        echeance = _date(_val(l, "echeance"))
        o = OrdreReparation.objects.filter(numero_facture__iexact=numero).first() if type_ == "Client" else None
        if o is not None:                       # facture d'une réparation : déjà dans le logiciel (montant et paiements réels)
            if echeance and not o.echeance:
                o.echeance = echeance
                o.save(update_fields=["echeance"])
                c.maj += 1
            else:
                c.deja += 1
            continue
        statut = _cle(_val(l, "statut"))
        paye = _nombre(_val(l, "montant paye"))
        reference = _une_ligne(_val(l, "n or"), 60)
        champs = dict(date_emission=_date(_val(l, "date"), timezone.localdate()), echeance=echeance, type=type_,
                      tiers=_une_ligne(_val(l, "client"), 150) or "—", reference=reference, montant=montant,
                      annulee=statut.startswith("annul"), observations=_txt(_val(l, "observation")),
                      achat=achats.get(_cle(reference)) or achats.get(_cle(numero)))
        f = Facture.objects.filter(numero__iexact=numero, type=type_).first()
        if f is None:
            Facture.objects.create(numero=numero, montant_paye_saisi=paye, **champs)
            c.crees += 1
            continue
        change = False
        for k, v in champs.items():
            if getattr(f, k) != v and not (k == "achat" and v is None):
                setattr(f, k, v)
                change = True
        if not f.paiements.exists() and f.montant_paye_saisi != paye:
            f.montant_paye_saisi = paye
            change = True
        if change:
            f.save()
            c.maj += 1
        else:
            c.deja += 1
    _rapporte(r, "Factures", c)


def _paiements(wb, r, utilisateur, achats):
    from .models import Depense, Facture
    ws = _feuille(wb, "Paiements")
    if ws is None:
        return
    c = _Compteur()
    vus = {}
    ignores_dep = 0
    for l in _lignes(ws):
        montant = _nombre(_val(l, "montant"))
        if not montant:
            continue
        sens = "paye" if _cle(_val(l, "sens")).startswith("pay") else "recu"
        d = _date(_val(l, "date"), timezone.localdate())
        compte = _cle(_val(l, "compte"))
        mode = mode_depuis(_val(l, "mode"), defaut={"caisse": "especes", "mobile money": "mobile"}.get(compte, "virement"))
        doc = _une_ligne(_val(l, "n facture"), 60)
        tiers = _une_ligne(_val(l, "client"), 150)
        ref = _txt(_val(l, "ref"))
        if sens == "paye" and not ref.upper().startswith("PAY-"):
            # Un paiement qui n'est que la sortie d'une dépense déjà saisie : la dépense suffit (sinon compté deux fois).
            dep = Depense.objects.filter(date__date=d, montant=montant)
            if any((not tiers or _cle(x.fournisseur) == _cle(tiers)) for x in dep) and not (achats.get(_cle(doc))):
                ignores_dep += 1
                c.deja += 1
                continue
        champs = dict(montant=montant, mode=mode, tiers=tiers, document=doc,
                      reference_paiement=_une_ligne(_val(l, "n transaction"), 80), observations=_txt(_val(l, "observation")))
        creation = {"libelle": "Paiement fournisseur" if sens == "paye" else "Paiement reçu"}
        extra = {}
        if sens == "paye":
            a = achats.get(_cle(doc))
            if a:
                extra["achat"] = a
                creation["libelle"] = f"Paiement achat {a.reference} — {a.designation}"[:200]
        f = Facture.objects.filter(numero__iexact=doc).first() if doc else None
        if f:
            extra["facture"] = f
        _enregistrer_paiement(c, vus, sens, ref, d, champs, utilisateur, extra, creation)
    _rapporte(r, "Paiements", c)
    if ignores_dep:
        r.note(f"Paiements : {ignores_dep} paiement(s) correspondai(en)t à une dépense déjà enregistrée ; la dépense suffit.")


def _caisse(wb, r, utilisateur):
    from .models import Depense, MouvementCaisse, Paiement
    ws = _feuille(wb, "Caisse")
    if ws is None:
        return
    c = _Compteur()
    deja_ailleurs = 0
    vus = {}
    for l in _lignes(ws):
        entree, sortie = _nombre(_val(l, "entree")), _nombre(_val(l, "sortie"))
        if not (entree or sortie):
            continue
        d = _date(_val(l, "date"), timezone.localdate())
        ref = _txt(_val(l, "ref"))
        haut = ref.upper()
        if haut.startswith(("REC-", "PAY-", "DEP-")):        # ligne recopiée par le logiciel lors d'un export
            deja_ailleurs += 1
            c.deja += 1
            continue
        libelle = _une_ligne(_val(l, "libelle")) or "Mouvement de caisse"
        categorie = _categorie_caisse(_val(l, "categorie"))
        m = _par_reference(MouvementCaisse, ref) if haut.startswith("CAI-") else None
        champs = dict(date=d, libelle=libelle, categorie=categorie, entree=entree, sortie=sortie,
                      piece=_une_ligne(_val(l, "piece"), 80), observations=_txt(_val(l, "observation")))
        if m is not None:
            change = False
            for k, v in champs.items():
                if getattr(m, k) != v:
                    setattr(m, k, v)
                    change = True
            if change:
                m.save()
                c.maj += 1
            else:
                c.deja += 1
            continue
        # La même somme déjà enregistrée en espèces comme recette, paiement ou dépense → déjà dans la caisse du logiciel.
        if entree and categorie in ("Encaissement", "Autre") and Paiement.objects.filter(sens="recu", mode="especes", date__date=d, montant=entree).exists():
            deja_ailleurs += 1
            c.deja += 1
            continue
        if sortie and (Depense.objects.filter(mode="especes", date__date=d, montant=sortie).exists()
                       or Paiement.objects.filter(sens="paye", mode="especes", date__date=d, montant=sortie).exists()):
            deja_ailleurs += 1
            c.deja += 1
            continue
        cle = (d, entree, sortie, _cle(libelle))
        vus[cle] = vus.get(cle, 0) + 1
        if MouvementCaisse.objects.filter(date=d, entree=entree, sortie=sortie, libelle=libelle).count() >= vus[cle]:
            c.deja += 1
            continue
        MouvementCaisse.objects.create(reference=ref[:30] if ref and not haut.startswith("CAI-") else "", par=utilisateur, **champs)
        c.crees += 1
    _rapporte(r, "Caisse (solde initial, apports, retraits…)", c)
    if deja_ailleurs:
        r.note(f"Caisse : {deja_ailleurs} ligne(s) déjà présente(s) comme recette, paiement ou dépense en espèces (non recopiées).")
