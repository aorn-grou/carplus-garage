"""Synchronisation entre appareils (application en ligne uniquement : settings.SYNCHRO = True).

Principe :
- chaque appareil a toute la base et travaille même sans Internet ;
- chaque modification est notée dans « synchro_attente » ; à la connexion, on l'envoie au serveur
  et on reçoit ce que les autres appareils ont fait ;
- chaque appareil crée ses lignes dans sa propre plage d'identifiants (appareil n × 1 000 000 000),
  donc deux appareils ne peuvent jamais créer le même identifiant ;
- les numéros officiels (FAC, n° de réparation, ID client, bon de dépense) sont donnés par le serveur.
"""
import json
import os
import time

from django.apps import apps
from django.conf import settings
from django.core import serializers
from django.core.serializers.json import DjangoJSONEncoder
from django.db import connection, models, transaction
from django.db.models.query import QuerySet
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_save

# Ordre d'application : les tables « parents » avant les « enfants »
TABLES = ["auth.user", "garage.parametres", "garage.systeme", "garage.typeentretien", "garage.listechoix", "garage.client",
          "garage.vehicule", "garage.changementproprietaire", "garage.ordrereparation", "garage.notevisite", "garage.pointage",
          "garage.entretien", "garage.ligneordre", "garage.photodegat", "garage.achat", "garage.facture", "garage.paiement",
          "garage.depense", "garage.mouvementcaisse", "garage.rappel", "garage.contactclient", "garage.journal"]
PLAGE = 10 ** 9

_etat = {"actif": False, "application": False, "appareil": None}


def _fichier_etat():
    return settings.DATA_DIR / "synchro.json"


def lire_etat():
    try:
        return json.loads(_fichier_etat().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def ecrire_etat(**changes):
    e = lire_etat()
    e.update(changes)
    _fichier_etat().write_text(json.dumps(e), encoding="utf-8")
    return e


def _sql(requete, params=()):
    with connection.cursor() as c:
        c.execute(requete, params)
        try:
            return c.fetchall()
        except Exception:
            return []


def _tables_internes():
    _sql("CREATE TABLE IF NOT EXISTS synchro_attente (t TEXT NOT NULL, pk INTEGER NOT NULL, m INTEGER NOT NULL, PRIMARY KEY (t, pk))")
    _sql("CREATE TABLE IF NOT EXISTS synchro_fichiers (chemin TEXT PRIMARY KEY)")


def _ms():
    return int(time.time() * 1000)


# ------------------------------------------------------------------ enregistrement des modifications
def _label(modele):
    return modele._meta.label_lower


def marquer(t, pk):
    if _etat["actif"] and not _etat["application"] and t in TABLES and pk is not None:
        _sql("INSERT OR REPLACE INTO synchro_attente (t, pk, m) VALUES (%s, %s, %s)", (t, int(pk), _ms()))


def _fichiers_de(instance):
    for f in instance._meta.fields:
        if isinstance(f, models.FileField):
            nom = getattr(instance, f.attname)
            if nom:
                yield str(nom)


def _apres_enregistrement(sender, instance, raw=False, **kw):
    if raw:
        return
    t = _label(sender)
    if t not in TABLES:
        return
    marquer(t, instance.pk)
    if _etat["actif"] and not _etat["application"]:
        for chemin in _fichiers_de(instance):
            _sql("INSERT OR IGNORE INTO synchro_fichiers (chemin) VALUES (%s)", (chemin,))


def _apres_suppression(sender, instance, **kw):
    marquer(_label(sender), instance.pk)


def _m2m(sender, instance, action, reverse, model, pk_set, **kw):
    if not action.startswith("post_"):
        return
    if not reverse:
        marquer(_label(type(instance)), instance.pk)
    else:
        for pk in (pk_set or []):
            marquer(_label(model), pk)


def _identifiant_de_l_appareil(sender, instance, raw=False, **kw):
    """Nouvelle ligne : identifiant pris dans la plage de cet appareil (jamais le même qu'un autre appareil)."""
    if raw or not _etat["actif"] or not _etat["appareil"] or _label(sender) not in TABLES:
        return
    if not instance._state.adding or instance.pk is not None:
        return
    base = _etat["appareil"] * PLAGE
    table, col = sender._meta.db_table, sender._meta.pk.column
    r = _sql(f'SELECT MAX("{col}") FROM "{table}" WHERE "{col}" >= %s AND "{col}" < %s', (base, base + PLAGE))
    instance.pk = (r[0][0] or base) + 1


_update_origine = QuerySet.update


def _update_suivi(self, **kwargs):
    """Les mises à jour en série (qs.update) ne passent pas par save() : on les note aussi."""
    t = _label(self.model)
    pks = list(self.values_list("pk", flat=True)) if (_etat["actif"] and not _etat["application"] and t in TABLES) else []
    n = _update_origine(self, **kwargs)
    for pk in pks:
        marquer(t, pk)
    return n


def brancher():
    """Appelé au démarrage de l'application en ligne."""
    _tables_internes()
    for t in TABLES:
        m = apps.get_model(t)
        post_save.connect(_apres_enregistrement, sender=m, dispatch_uid=f"sync-save-{t}")
        post_delete.connect(_apres_suppression, sender=m, dispatch_uid=f"sync-del-{t}")
        pre_save.connect(_identifiant_de_l_appareil, sender=m, dispatch_uid=f"sync-pk-{t}")
    m2m_changed.connect(_m2m, dispatch_uid="sync-m2m")
    QuerySet.update = _update_suivi
    e = lire_etat()
    if e.get("appareil") and e.get("jeton"):
        activer(e["appareil"])


def activer(appareil):
    _etat["appareil"] = int(appareil)
    _etat["actif"] = True


def tout_marquer():
    """Premier appareil du garage : tout ce qui existe déjà part sur le serveur."""
    m = _ms()
    for t in TABLES:
        for pk in apps.get_model(t).objects.values_list("pk", flat=True):
            _sql("INSERT OR REPLACE INTO synchro_attente (t, pk, m) VALUES (%s, %s, %s)", (t, pk, m))
    for t in TABLES:
        M = apps.get_model(t)
        champs = [f.name for f in M._meta.fields if isinstance(f, models.FileField)]
        for f in champs:
            for nom in M.objects.exclude(**{f: ""}).values_list(f, flat=True):
                _sql("INSERT OR IGNORE INTO synchro_fichiers (chemin) VALUES (%s)", (str(nom),))


def nb_en_attente():
    _tables_internes()
    return _sql("SELECT COUNT(*) FROM synchro_attente")[0][0]


# ------------------------------------------------------------------ envoi
def _serialiser(obj):
    return serializers.serialize("python", [obj], use_natural_foreign_keys=True)[0]


def preparer(limite=200):
    """Les modifications à envoyer (JSON)."""
    lignes = []
    for t, pk, m in _sql("SELECT t, pk, m FROM synchro_attente ORDER BY m LIMIT %s", (limite,)):
        obj = apps.get_model(t).objects.filter(pk=pk).first()
        lignes.append({"t": t, "pk": pk, "m": m, "d": _serialiser(obj) if obj else None})
    return json.dumps(lignes, cls=DjangoJSONEncoder)


def envoyes(lignes_json):
    """Le serveur a bien reçu : on retire ces lignes de la file (sauf si elles ont été modifiées depuis)."""
    for l in json.loads(lignes_json):
        _sql("DELETE FROM synchro_attente WHERE t = %s AND pk = %s AND m = %s", (l["t"], l["pk"], l["m"]))


def fichiers_a_envoyer():
    return [c for (c,) in _sql("SELECT chemin FROM synchro_fichiers")]


def fichier_envoye(chemin):
    _sql("DELETE FROM synchro_fichiers WHERE chemin = %s", (chemin,))


# ------------------------------------------------------------------ réception
def appliquer(lignes_json):
    """Applique ce que les autres appareils ont fait. Renvoie la liste des photos à télécharger."""
    lignes = json.loads(lignes_json)
    rang = {t: i for i, t in enumerate(TABLES)}
    lignes.sort(key=lambda l: rang.get(l["t"], 99))
    manquants = []
    _etat["application"] = True
    try:
        with transaction.atomic():
            for l in lignes:
                t = l["t"]
                if t not in TABLES:
                    continue
                # modification locale plus récente, pas encore envoyée : elle sera envoyée au prochain tour
                r = _sql("SELECT m FROM synchro_attente WHERE t = %s AND pk = %s", (t, l["pk"]))
                if r and r[0][0] > (l.get("m") or 0):
                    continue
                M = apps.get_model(t)
                if l.get("d") is None:
                    try:
                        with transaction.atomic():
                            M.objects.filter(pk=l["pk"]).delete()
                    except Exception:
                        pass
                    continue
                for obj in serializers.deserialize("python", [l["d"]], ignorenonexistent=True,
                                                   handle_forward_references=True):
                    if t == "garage.depense":       # dépense d'avant la v1.14 : ancien code de catégorie → libellé
                        from .models import ANCIENNES_CATEGORIES
                        o = obj.object
                        o.categorie = ANCIENNES_CATEGORIES.get(o.categorie, o.categorie)
                    obj.save()
                    for chemin in _fichiers_de(obj.object):
                        if not (settings.MEDIA_ROOT / chemin).exists():
                            manquants.append(chemin)
    finally:
        _etat["application"] = False
    _dedoublonner_alertes()
    return json.dumps(manquants)


def _dedoublonner_alertes():
    """Deux appareils peuvent créer chacun l'alerte d'un même entretien : on n'en garde qu'une (toujours la même)."""
    from .models import Rappel
    from django.db.models import Count, Min
    for g in (Rappel.objects.filter(statut="a_faire", entretien__isnull=False).values("entretien")
              .annotate(n=Count("pk"), garde=Min("pk")).filter(n__gt=1)):
        Rappel.objects.filter(statut="a_faire", entretien_id=g["entretien"]).exclude(pk=g["garde"]).delete()


def ecrire_fichier(chemin, contenu):
    f = settings.MEDIA_ROOT / chemin
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(bytes(contenu.to_py()) if hasattr(contenu, "to_py") else bytes(contenu))


def lire_fichier(chemin):
    f = settings.MEDIA_ROOT / chemin
    return f.read_bytes() if f.exists() else None


# ------------------------------------------------------------------ appareil qui rejoint le garage
def vider_pour_rejoindre():
    """Un nouvel appareil prend les données du garage : on efface ses données d'essai."""
    _etat["application"] = True
    try:
        with transaction.atomic():
            for t in reversed(TABLES):
                if t not in ("garage.parametres", "garage.systeme", "garage.typeentretien"):
                    apps.get_model(t).objects.all().delete()
        _sql("DELETE FROM synchro_attente")
        _sql("DELETE FROM synchro_fichiers")
    finally:
        _etat["application"] = False


# ------------------------------------------------------------------ petites fonctions pour le moteur (JavaScript)
def etat_json():
    e = lire_etat()
    e["attente"] = nb_en_attente()
    return json.dumps(e)


def ecrire_etat_json(changes_json):
    ecrire_etat(**json.loads(changes_json))


def fichiers_a_envoyer_json():
    return json.dumps(fichiers_a_envoyer())


def appliquer_reponse(texte):
    """Réponse du serveur : on applique les lignes reçues. Renvoie seq, encore et les photos à télécharger."""
    r = json.loads(texte)
    manquants = json.loads(appliquer(json.dumps(r.get("lignes") or []))) if r.get("lignes") else []
    return json.dumps({"seq": r.get("seq", 0), "encore": bool(r.get("encore")), "manquants": manquants})


def inscrire(appareil, jeton, code, mode):
    """Cet appareil fait maintenant partie du garage."""
    if mode == "rejoindre":
        vider_pour_rejoindre()
    ecrire_etat(appareil=int(appareil), jeton=jeton, code=code, depuis=0, dernier_ok=None)
    activer(appareil)
    if mode == "creer":
        tout_marquer()
