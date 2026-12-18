"""Import du classeur Excel du garage (« CAR SERVICE Plus V1 Base ») : toutes les feuilles d'un coup.

Le classeur « Gestion financière » (Tableau de bord, Achats, Recettes, Dépenses, Factures, Paiements, Caisse,
Paramètres) est reconnu aussi : voir excel_finance.py.
Feuilles reconnues : CLIENTS, VÉHICULES, ORDRES, ACHAT, ETAT DE DEPENSE, journale, PARAMÈTRES,
les feuilles de facture (FACTURE N° : FAC-…) et les check-lists après réparation.
On peut relancer l'import : ce qui existe déjà n'est pas recréé.
"""
import re
import unicodedata
from datetime import date, datetime, time
from decimal import Decimal

from django.db import transaction
from django.utils import timezone


# ------------------------------------------------------------------ petits outils
def _txt(v):
    if v is None:
        return ""
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return re.sub(r"\s+", " ", str(v)).strip()


def _cle(v):
    """Nom comparable : sans accents, sans majuscules, espaces simplifiés."""
    t = unicodedata.normalize("NFKD", _txt(v)).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def _vide(v):
    return _txt(v) in ("", "0", "#REF!")


def _date(v, defaut=None):
    """Accepte les vraies dates Excel et les textes « 28/07/206 », « O1/O6/2026 »… (fautes de frappe courantes)."""
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    t = _txt(v).replace("O", "0").replace("o", "0")
    m = re.match(r"^(\d{1,2})[/.-](\d{1,2})[/.-](\d{2,4})$", t)
    if m:
        j, mo, a = (int(x) for x in m.groups())
        if a < 100:
            a += 2000
        elif a < 1000:          # « 206 », « 207 » : 2026 mal tapé
            a = 2026
        try:
            return date(a, mo, j)
        except ValueError:
            pass
    return defaut


def _dt(d):
    return timezone.make_aware(datetime.combine(d, time(8, 0))) if d else None


def _telephone(v):
    """« 341118002 » → « 034 11 180 02 » ; garde le texte tel quel s'il est déjà écrit."""
    t = _txt(v)
    chiffres = re.sub(r"\D", "", t)
    if len(chiffres) == 9 and chiffres[0] in "23":
        chiffres = "0" + chiffres
    if len(chiffres) == 10 and chiffres.startswith("0"):
        return f"{chiffres[:3]} {chiffres[3:5]} {chiffres[5:8]} {chiffres[8:]}"
    return t


def _nombre(v):
    try:
        return Decimal(str(v)).quantize(Decimal("1"))
    except Exception:
        return Decimal(0)


def _feuille(wb, *noms):
    cles = {_cle(n) for n in noms}
    for ws in wb.worksheets:
        if _cle(ws.title) in cles:
            return ws
    return None


def _lignes(ws):
    """Lignes d'un tableau (1re ligne = titres) → liste de dict {titre normalisé: valeur}."""
    rows = list(ws.iter_rows(values_only=True))
    if not rows:
        return []
    titres = [_cle(t) for t in rows[0]]
    out = []
    for r in rows[1:]:
        d = {t: v for t, v in zip(titres, r) if t}
        if any(not _vide(v) for k, v in d.items() if k not in ("n", "total")):
            out.append(d)
    return out


STATUTS = {"en attente": "recu", "diagnostic": "diagnostic", "devis en cours": "devis",
           "attente validation client": "devis", "pieces commandees": "attente_pieces",
           "en reparation": "reparation", "controle qualite": "reparation", "termine": "pret",
           "pret": "pret", "livre": "livre", "annule": "annule"}


def _categorie_depense(texte, cat_excel=""):
    t = _cle(texte + " " + cat_excel)
    for mots, cat in ((("essence", "gasoil", "carburant"), "Carburant"), (("taxi", "transport"), "Transport"),
                      (("avance", "salaire", "paie"), "Salaires"), (("mecanique", "outil", "cle ", "compresseur"), "Outillage"),
                      (("huile", "graisse", "liquide"), "Consommables / huile"), (("telephone", "credit"), "Téléphone / Internet"),
                      (("piece",), "Achat de pièces")):
        if any(m in t + " " for m in mots):
            return cat
    return "Autres"


# ------------------------------------------------------------------ import principal
class Rapport:
    def __init__(self):
        self.lignes, self.remarques = [], []

    def ajoute(self, quoi, crees, deja=0):
        self.lignes.append((quoi, crees, deja))

    def note(self, texte):
        self.remarques.append(texte)


def importer_classeur(fichier, utilisateur=None):
    from openpyxl import load_workbook
    wb = load_workbook(fichier, data_only=True)
    r = Rapport()
    from .excel_finance import est_classeur_finance, importer_finance
    finance = est_classeur_finance(wb)
    with transaction.atomic():
        clients = _clients(wb, r)
        vehicules = _vehicules(wb, r, clients)
        ordres = _ordres(wb, r, clients, vehicules, utilisateur)
        _factures_et_checklists(wb, r, clients, ordres, utilisateur)
        if finance:            # classeur « Gestion financière » : ses feuilles Achats, Paramètres… ont leur propre format
            importer_finance(wb, r, utilisateur)
        else:
            _achats(wb, r, utilisateur)
            _parametres(wb, r)
        _etat_depense(wb, r, ordres, utilisateur)
        _journal(wb, r, utilisateur)
    r.finance = finance
    return r


def _trouve_client(clients, nom):
    from .models import Client
    k = _cle(nom)
    if not k:
        return None
    if k in clients:
        return clients[k]
    for c in Client.objects.all():
        if _cle(c.nom) == k:
            clients[k] = c
            return c
    return None


def _clients(wb, r):
    from .models import Client
    ws = _feuille(wb, "CLIENTS")
    clients, crees, deja = {}, 0, 0
    if not ws:
        return clients
    for l in _lignes(ws):
        nom = " ".join(x for x in (_txt(l.get("nom")), _txt(l.get("prenom"))) if x)
        if not nom:
            continue
        code = _txt(l.get("id client")).upper()
        n = int(code[4:]) if re.match(r"^CLI-\d+$", code) else None
        existant = _trouve_client(clients, nom)
        if existant:
            clients[_cle(nom)] = existant
            deja += 1
            continue
        champs = dict(nom=nom, type="societe" if "soci" in _cle(l.get("type")) else "particulier",
                      telephone=_telephone(l.get("telephone")), whatsapp=_telephone(l.get("whatsapp")),
                      adresse=_txt(l.get("ville") or l.get("adresse")), nif=_txt(l.get("nif")), stat=_txt(l.get("stat")))
        if n and not Client.objects.filter(pk=n).exists():
            champs["pk"] = n                       # garde le même ID client (CLI-00000x) que dans Excel
        elif n:
            r.note(f"{nom} : l'ID {code} est déjà pris dans le logiciel, un autre numéro lui a été donné.")
        c = Client.objects.create(**champs)
        d = _date(l.get("date creation"))
        if d:
            c.cree_le = _dt(d)
            Client.objects.filter(pk=c.pk).update(cree_le=c.cree_le)
        clients[_cle(nom)] = c
        crees += 1
    r.ajoute("Clients et sociétés", crees, deja)
    return clients


def _vehicules(wb, r, clients):
    from .models import Client, Vehicule
    ws = _feuille(wb, "VÉHICULES", "VEHICULES")
    vehicules, crees, deja = [], 0, 0
    if not ws:
        return vehicules
    carbu = {"diesel": "diesel", "gasoil": "diesel", "essence": "essence", "hybride": "hybride", "electrique": "electrique"}
    for l in _lignes(ws):
        marque, modele, nom = _txt(l.get("marque")), _txt(l.get("modele")), _txt(l.get("client"))
        if not (marque or modele):
            continue
        vin = _txt(l.get("vin")).upper().replace(" ", "")
        vin = "" if vin == "0" else vin
        ident = _txt(l.get("id vehicule")).upper().replace(" ", "")
        immat = _txt(l.get("immatriculation")).upper().replace(" ", "")
        immat = "" if immat == "0" else immat
        v = (Vehicule.objects.filter(vin__iexact=vin).first() if vin else None) or \
            (Vehicule.objects.filter(immatriculation=immat).first() if immat else None)
        if not v and not immat:
            immat = ("SP-" + (re.sub(r"[^A-Z0-9]", "", ident)[-6:] if ident else vin[-8:] or str(Vehicule.objects.count() + 1)))[:20]
            v = Vehicule.objects.filter(immatriculation=immat).first()
        if v:
            deja += 1
        else:
            proprio = _trouve_client(clients, nom) or Client.objects.create(nom=nom or "Propriétaire inconnu")
            clients.setdefault(_cle(proprio.nom), proprio)
            annee = _txt(l.get("annee"))
            km = re.sub(r"\D", "", _txt(l.get("kilometrage")))
            notes = [f"Repris du classeur Excel ({ident})" if ident else "Repris du classeur Excel"]
            if immat.startswith("SP-"):
                notes.append("Immatriculation non notée dans Excel : « SP- » = sans plaque, à corriger.")
            if _txt(l.get("boite")):
                notes.append(f"Boîte : {_txt(l.get('boite'))}")
            v = Vehicule.objects.create(
                proprietaire=proprio, immatriculation=immat, marque=marque, modele=modele or "?",
                annee=int(annee) if annee.isdigit() and int(annee) > 1900 else None, vin=vin,
                carburant=carbu.get(_cle(l.get("carburant")), ""), kilometrage=int(km) if km else 0,
                categorie="moto" if "moto" in _cle(marque + " " + modele) else "voiture", notes="\n".join(notes))
            crees += 1
        vehicules.append((v, _cle(nom), _cle(marque), _cle(modele), vin, immat))
    r.ajoute("Véhicules", crees, deja)
    return vehicules


def _trouve_vehicule(vehicules, vin="", immat="", nom="", marque="", modele=""):
    from .models import Vehicule
    vin = _txt(vin).upper().replace(" ", "")
    immat = _txt(immat).upper().replace(" ", "")
    if vin and vin != "0":
        v = Vehicule.objects.filter(vin__iexact=vin).first()
        if v:
            return v
    if immat and immat != "0":
        v = Vehicule.objects.filter(immatriculation=immat).first()
        if v:
            return v
    for v, n, ma, mo, _, _ in vehicules:
        if n == _cle(nom) and ma == _cle(marque) and mo == _cle(modele):
            return v
    return None


def _ordres(wb, r, clients, vehicules, utilisateur):
    from .models import NoteVisite, OrdreReparation
    ws = _feuille(wb, "ORDRES")
    ordres, crees, deja = {}, 0, 0
    if not ws:
        return ordres
    for l in _lignes(ws):
        num = _txt(l.get("n or"))
        v = _trouve_vehicule(vehicules, l.get("vin"), l.get("immat"), l.get("client"), l.get("marque"), l.get("modele"))
        if not v:
            if num:
                r.note(f"OR n°{num} : véhicule introuvable, ligne ignorée.")
            continue
        client = _trouve_client(clients, l.get("client")) or v.proprietaire
        entree, prevue = _date(l.get("date entree")), _date(l.get("date prevue"))
        numero = f"2026-{int(num):05d}" if num.isdigit() else ""
        o = OrdreReparation.objects.filter(numero=numero, vehicule=v).first() if numero else None
        if o:
            deja += 1
            ordres[num] = o
            continue
        if numero and OrdreReparation.objects.filter(numero=numero).exists():
            numero = ""                            # numéro déjà pris : le logiciel en donne un autre
        statut = STATUTS.get(_cle(l.get("statut")), "recu")
        reception = entree or min(x for x in (timezone.localtime(client.cree_le).date(), prevue) if x)
        o = OrdreReparation(vehicule=v, client=client, numero=numero, statut=statut,
                            date_reception=_dt(reception),
                            kilometrage=int(_nombre(l.get("km entree"))) if not _vide(l.get("km entree")) else 0,
                            probleme=f"Repris du classeur Excel (OR n°{num}).", cree_par=utilisateur)
        if statut == "livre":
            o.date_livraison = _dt(prevue or reception)
        o.save()
        texte = []
        if _txt(l.get("mecanicien")):
            texte.append(f"Mécanicien(s) : {_txt(l.get('mecanicien'))}")
        if not entree:
            texte.append("Date d'entrée non notée dans Excel.")
        if prevue:
            texte.append(f"Date prévue de sortie : {prevue:%d/%m/%Y}")
        if texte:
            NoteVisite.objects.create(ordre=o, auteur=utilisateur, texte="\n".join(texte))
        ordres[num] = o
        crees += 1
    r.ajoute("Réparations (ordres)", crees, deja)
    return ordres


def _cellules(ws):
    return [[_txt(c) for c in row] for row in ws.iter_rows(values_only=True)]


def _cherche(cells, motif):
    for row in cells:
        for c in row:
            m = re.search(motif, c, re.I)
            if m:
                return m
    return None


def _ordre_du_vehicule(v, ordres):
    """La réparation de ce véhicule : celle du classeur si possible, sinon la plus récente."""
    for o in ordres.values():
        if o.vehicule_id == v.pk:
            return o
    return v.ordres.order_by("-date_reception").first()


def _factures_et_checklists(wb, r, clients, ordres, utilisateur):
    from .models import LigneOrdre, NoteVisite, OrdreReparation, Parametres, Vehicule
    factures = checks = 0
    for ws in wb.worksheets:
        cells = _cellules(ws)
        m_fac = _cherche(cells, r"FACTURE\s*N°\s*:?\s*(.*)$")
        m_check = _cherche(cells, r"CHECK-?LIST")
        if not (m_fac or m_check):
            continue
        m_vin = _cherche(cells, r"VIN\s*:\s*([A-Z0-9]+)")
        m_cli = _cherche(cells, r"ID Client\s*:\s*CLI-0*(\d+)")
        v = Vehicule.objects.filter(vin__iexact=m_vin.group(1)).first() if m_vin else None
        if m_fac:
            num = re.sub(r"\D", "", m_fac.group(1))
            if not num:
                r.note(f"Feuille « {ws.title} » : facture pro forma sans numéro (« {m_fac.group(1).strip()} »), "
                       "non importée. Elle peut être refaite comme devis dans le logiciel.")
                continue
            numero = f"FAC-{int(num):06d}"
            if OrdreReparation.objects.filter(numero_facture=numero).exists():
                factures += 0
                r.note(f"Facture {numero} : déjà dans le logiciel.")
                continue
            if not v and m_cli:
                o = OrdreReparation.objects.filter(client_id=int(m_cli.group(1))).order_by("-date_reception").first()
            else:
                o = _ordre_du_vehicule(v, ordres) if v else None
            if not o or o.numero_facture:
                r.note(f"Feuille « {ws.title} » : réparation de la facture {numero} introuvable, non importée.")
                continue
            m_date = _cherche(cells, r"Date\s*:\s*(\d{1,2}/\d{1,2}/\d{2,4})")
            debut = next((i for i, row in enumerate(cells) if row and row[0] == "N°" and "Désignation" in row[1:3]), None)
            if debut is None:
                continue
            o.lignes.all().delete()
            total_excel = 0
            for row in cells[debut + 1:]:
                row = (row + [""] * 5)[:5]
                design, qte, pu, mt = row[1], row[2], row[3], row[4]
                if design.upper().startswith("TOTAL"):
                    total_excel = _nombre(mt)
                    break
                if not design or design.lower().startswith("achat des pi"):
                    continue
                if pu:
                    LigneOrdre.objects.create(ordre=o, type="piece", designation=design, quantite=Decimal(qte or 1),
                                              prix_unitaire=_nombre(pu))
                elif mt:
                    LigneOrdre.objects.create(ordre=o, type="mo", designation=design, quantite=1, prix_unitaire=_nombre(mt))
                else:                                          # détail compris dans la ligne au-dessus : « inclus »
                    LigneOrdre.objects.create(ordre=o, type="mo", designation=design, quantite=1, prix_unitaire=0)
            o.numero_facture = numero
            o.date_facture = _date(m_date.group(1)) if m_date else timezone.localdate()
            o.save()
            p = Parametres.get()
            if p.prochain_numero_facture <= int(num):
                p.prochain_numero_facture = int(num) + 1
                p.save(update_fields=["prochain_numero_facture"])
            o.refresh_from_db()
            if total_excel and o.total != total_excel:
                r.note(f"Facture {numero} : total Excel {total_excel:,} Ar, total recalculé {o.total:,} Ar — à vérifier.".replace(",", " "))
            factures += 1
        else:
            o = _ordre_du_vehicule(v, ordres) if v else None
            if not o:
                r.note(f"Feuille « {ws.title} » : véhicule de la check-list introuvable.")
                continue
            if o.notes.filter(texte__startswith="CHECK-LIST").exists():
                continue
            texte = "\n".join(" ".join(c for c in row if c) for row in cells if any(row))
            debut = texte.find("CHECK-LIST")
            NoteVisite.objects.create(ordre=o, auteur=utilisateur, texte=texte[debut:])
            defauts = [re.sub(r"^☒\s*", "", c) for row in cells for c in row if c.startswith("☒")]
            pieces = []
            for i, row in enumerate(cells):
                if row and row[0].startswith("10.") and "ces remplac" in row[0]:
                    for row2 in cells[i + 2:]:
                        if not row2 or not row2[0].isdigit():
                            break
                        pieces.append(f"{row2[1]} × {row2[2] or 1}")
            obs = []
            for i, row in enumerate(cells):
                if any(c.startswith("12.") for c in row):
                    for row2 in cells[i + 1:]:
                        t = " ".join(c for c in row2 if c)
                        if t.startswith("Validation"):
                            break
                        if t:
                            obs.append(t)
            if pieces and not o.travaux:
                o.travaux = "Pièces remplacées :\n" + "\n".join(pieces)
            if (defauts or obs) and not o.recommandations:
                o.recommandations = "\n".join(["À faire / à surveiller :"] + [f"- {d}" for d in defauts] + [""] + obs).strip()
            m_d = _cherche(cells, r"Date\s*:\s*(\d{1,2}/\d{1,2}/\d{4})")
            if m_d and o.statut == "livre":
                o.date_livraison = _dt(_date(m_d.group(1)))
            o.save()
            checks += 1
    r.ajoute("Factures (lignes et numéro)", factures)
    r.ajoute("Check-lists après réparation", checks)


def _depense(r, d, montant, motif, categorie, fournisseur="", ordre=None, utilisateur=None, mode="especes"):
    """Crée la dépense sauf si elle est déjà là. Deux lignes identiques dans Excel (ex. 2 repas le même jour) restent deux dépenses."""
    from .models import Depense
    dt = _dt(d) or timezone.now()
    cle = (dt.date(), montant, motif)
    vus = r.__dict__.setdefault("_vus", {})
    vus[cle] = vus.get(cle, 0) + 1
    if Depense.objects.filter(date__date=dt.date(), montant=montant, motif=motif).count() >= vus[cle]:
        return False
    Depense.objects.create(date=dt, montant=montant, motif=motif, categorie=categorie, avec_facture=False,
                           fournisseur=fournisseur, ordre=ordre, par=utilisateur, mode=mode)
    return True


def _achats(wb, r, utilisateur):
    ws = _feuille(wb, "ACHAT", "ACHATS")
    if not ws:
        return
    crees = deja = 0
    total_calcule = 0
    for l in _lignes(ws):
        design = _txt(l.get("designation"))
        if not design or design.upper() == "TOTAL":
            continue
        qte = _nombre(l.get("quantite") or 1) or 1
        montant = _nombre(l.get("total")) or qte * _nombre(l.get("prix unitaire"))
        if not montant:
            continue
        total_calcule += montant
        details = ", ".join(x for x in (_txt(l.get("marque")), _txt(l.get("referance") or l.get("reference"))) if x)
        motif = design + (f" ({details})" if details else "") + (f" × {qte}" if qte > 1 else "")
        just = _txt(l.get("justification de l achat"))
        if just:
            motif += f" — {just}"
        ok = _depense(r, _date(l.get("date")), montant, motif[:250],
                      _categorie_depense(design, _txt(l.get("categorie de l outils"))), _txt(l.get("fournisseur")),
                      utilisateur=utilisateur)
        crees, deja = crees + ok, deja + (not ok)
    r.ajoute("Achats (dépenses sans facture)", crees, deja)
    rows = list(ws.iter_rows(values_only=True))
    total_excel = next((_nombre(row[10]) for row in rows if len(row) > 10 and _txt(row[2]).upper() == "TOTAL"), None)
    if total_excel is not None and total_excel != total_calcule:
        r.note(f"Feuille ACHAT : la case TOTAL d'Excel affiche {total_excel:,} Ar mais la somme réelle des achats est "
               f"{total_calcule:,} Ar (la formule Excel ne prend pas toutes les lignes). Le logiciel compte bien {total_calcule:,} Ar."
               .replace(",", " "))


def _etat_depense(wb, r, ordres, utilisateur):
    ws = _feuille(wb, "ETAT DE DEPENSE")
    if not ws:
        return
    cells = list(ws.iter_rows(values_only=True))
    debut = next((i for i, row in enumerate(cells) if _txt(row[0]) == "N°"), None)
    if debut is None:
        return
    crees = deja = 0
    jour = None
    for row in cells[debut + 1:]:
        row = list(row) + [None] * 8
        if _txt(row[1]).upper() == "TOTAL":
            break
        jour = _date(row[1], jour)
        motif = _txt(row[2])
        montant = _nombre(row[7])
        if not motif or not montant:
            continue
        lieu = ", ".join(x for x in (_txt(row[3]), _txt(row[4])) if x)
        ordre = None
        m = re.search(r"sur\s+([A-Za-z0-9 -]+)\(([^)]*)\)", motif)
        if m:                                        # « Avance mec sur ISUZU(José/Mily) » → la réparation de l'Isuzu
            for o in ordres.values():
                if _cle(m.group(1)) in _cle(o.vehicule.marque) and o.notes.filter(texte__icontains=m.group(2).split("/")[0]).exists():
                    ordre = o
        qte = _txt(row[5])
        if qte and qte not in ("1",):
            motif += f" (qté {qte} × {_txt(row[6])} Ar)"
        ok = _depense(r, jour, montant, motif[:250], _categorie_depense(motif), lieu, ordre, utilisateur)
        crees, deja = crees + ok, deja + (not ok)
    r.ajoute("État de dépense (dépenses sans facture)", crees, deja)


def _journal(wb, r, utilisateur):
    from .models import Paiement
    ws = _feuille(wb, "journale", "journal")
    if not ws:
        return
    crees = deja = 0
    for l in _lignes(ws):
        entree, sortie = _nombre(l.get("entree ar")), _nombre(l.get("sortie ar"))
        d = _date(l.get("date"))
        if not d or not (entree or sortie):
            continue
        libelle = " — ".join(x for x in (_txt(l.get("description")), _txt(l.get("client fournisseur")),
                                         _txt(l.get("observations")), f"réf. {_txt(l.get('n operation'))}"
                                         if _txt(l.get("n operation")) else "") if x)[:200]
        mode = "mobile" if "mvola" in _cle(libelle) or "orange money" in _cle(libelle) or "airtel" in _cle(libelle) else "especes"
        if entree:
            if Paiement.objects.filter(date__date=d, montant=entree, libelle=libelle).exists():
                deja += 1
                continue
            Paiement.objects.create(date=_dt(d), montant=entree, libelle=libelle, mode=mode, par=utilisateur)
            crees += 1
        else:
            ok = _depense(r, d, sortie, libelle, _categorie_depense(libelle), utilisateur=utilisateur, mode=mode)
            crees, deja = crees + ok, deja + (not ok)
    r.ajoute("Journal de caisse (entrées / sorties)", crees, deja)


def _parametres(wb, r):
    from .models import Parametres
    p = Parametres.get()
    change = []
    ws = _feuille(wb, "PARAMÈTRES", "PARAMETRES")
    if ws:
        vals = {_cle(row[0]): _txt(row[1]) for row in ws.iter_rows(values_only=True) if row and row[0]}
        if not p.adresse and vals.get("adresse"):
            p.adresse = ", ".join(x for x in (vals.get("adresse"), vals.get("ville")) if x)
            change.append("adresse")
    m = None
    for w in wb.worksheets:
        m = m or _cherche(_cellules(w), r"RIB\s+([A-Z]+)\s*:\s*([\d ]{10,}\d)")
    if m and not p.rib:
        p.banque, p.rib = m.group(1), m.group(2).strip()
        change.append(f"RIB {p.banque}")
    if change:
        p.save()
        r.note("Paramètres du garage complétés : " + ", ".join(change) + ".")
