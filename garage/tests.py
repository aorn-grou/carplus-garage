import io
import shutil
import tempfile

from django.contrib.auth.models import Group, User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from PIL import Image

from .models import Client, Depense, Journal, LigneOrdre, OrdreReparation, Paiement, PhotoDegat, Rappel, Vehicule
from .roles import ROLES

MEDIA = tempfile.mkdtemp()


def grosse_photo(l=4000, h=3000):
    buf = io.BytesIO()
    import random
    img = Image.effect_noise((l, h), 80).convert("RGB")
    img.save(buf, "JPEG", quality=98)
    return SimpleUploadedFile("facture.jpg", buf.getvalue(), content_type="image/jpeg")


@override_settings(MEDIA_ROOT=MEDIA)
class Base(TestCase):
    @classmethod
    def tearDownClass(cls):
        super().tearDownClass()
        shutil.rmtree(MEDIA, ignore_errors=True)

    def setUp(self):
        for r in ROLES:
            Group.objects.get_or_create(name=r)
        self.patron = User.objects.create_superuser("patron", "", "secret123")
        self.meca = User.objects.create_user("meca", password="secret123")
        self.meca.groups.add(Group.objects.get(name="Mécanicien"))
        self.caisse = User.objects.create_user("caisse", password="secret123")
        self.caisse.groups.add(Group.objects.get(name="Caisse"))
        self.cli = Client.objects.create(nom="Rakoto", telephone="0341234567")
        self.soc = Client.objects.create(nom="Société ABC", type="societe")
        self.v = Vehicule.objects.create(proprietaire=self.cli, immatriculation="1234 tba", marque="Toyota", modele="Hilux")
        self.client.login(username="patron", password="secret123")


class PhotosTests(Base):
    def test_photo_facture_compressee(self):
        brute = grosse_photo()
        taille_avant = brute.size
        d = Depense.objects.create(montant=10000, motif="Plaquettes", photo=brute)
        d.photo.open()
        img = Image.open(d.photo)
        self.assertLessEqual(max(img.size), 1600)
        self.assertLess(d.photo.size, taille_avant / 3)
        self.assertTrue(d.photo.name.endswith(".jpg"))

    def test_photo_degat_compressee(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Choc")
        p = PhotoDegat.objects.create(ordre=o, image=grosse_photo(3000, 4000))
        self.assertLessEqual(max(Image.open(p.image).size), 1600)

    def test_depense_avec_facture_exige_photo(self):
        r = self.client.post("/depenses/nouvelle/", {"avec_facture": "on", "montant": 5000, "categorie": "divers",
                                                     "motif": "Test", "mode": "especes"})
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Depense.objects.count(), 0)

    def test_depense_sans_facture_bon_interne(self):
        self.client.post("/depenses/nouvelle/", {"montant": 5000, "categorie": "divers", "motif": "Taxi", "mode": "especes"})
        d = Depense.objects.get()
        self.assertFalse(d.avec_facture)
        self.assertTrue(d.numero_bon.startswith("BI"))


class CalculsTests(Base):
    def test_totaux_ordre(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Freins", remise=5000)
        LigneOrdre.objects.create(ordre=o, designation="Plaquettes", quantite=2, prix_unitaire=45000)
        LigneOrdre.objects.create(ordre=o, type="mo", designation="Pose", quantite=1.5, prix_unitaire=20000)
        Paiement.objects.create(ordre=o, montant=50000, libelle="Acompte")
        Depense.objects.create(ordre=o, montant=60000, motif="Achat plaquettes", avec_facture=False)
        self.assertEqual(o.total_pieces, 90000)
        self.assertEqual(o.total_main_oeuvre, 30000)
        self.assertEqual(o.total, 115000)
        self.assertEqual(o.reste, 65000)
        self.assertEqual(o.marge, 55000)

    def test_numerotation(self):
        o1 = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="a")
        o2 = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="b")
        self.assertNotEqual(o1.numero, o2.numero)

    def test_caisse_periodes(self):
        Paiement.objects.create(montant=100000, libelle="x")
        Depense.objects.create(montant=30000, motif="y", avec_facture=False)
        for p in ("jour", "semaine", "mois", "annee"):
            r = self.client.get(f"/caisse/?periode={p}")
            self.assertEqual(r.context["total_e"], 100000, p)
            self.assertEqual(r.context["solde"], 70000, p)

    def test_caisse_rapide(self):
        self.client.post("/caisse/", {"sens": "sortie", "montant": 2000, "libelle": "Pain", "mode": "especes"})
        self.assertEqual(Depense.objects.get().numero_bon[:2], "BI")


class VehiculesTests(Base):
    def test_immatriculation_normalisee(self):
        self.assertEqual(self.v.immatriculation, "1234TBA")

    def test_changement_proprietaire_garde_historique(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange")
        self.v.changer_proprietaire(self.soc, self.patron)
        self.v.refresh_from_db()
        self.assertEqual(self.v.proprietaire, self.soc)
        self.assertIn(o, self.v.ordres.all())
        self.assertEqual(self.v.changements.count(), 1)

    def test_livraison_cree_rappel(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange")
        retour = timezone.localdate() + dt.timedelta(days=90)
        self.client.post(f"/atelier/{o.pk}/statut/", {"statut": "livre", "date_retour": retour.isoformat(), "motif_retour": "Vidange"})
        r = Rappel.objects.get()
        self.assertEqual((r.vehicule, r.date_prevue, r.motif), (self.v, retour, "Vidange"))

    def test_livraison_sans_date_aucun_rappel(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange")
        LigneOrdre.objects.create(ordre=o, designation="Pièce", prix_unitaire=100000)
        self.client.post(f"/atelier/{o.pk}/statut/", {"statut": "livre"})
        self.assertFalse(Rappel.objects.exists())   # le logiciel ne choisit aucune date tout seul

    def test_rappel_groupe_societe(self):
        Vehicule.objects.create(proprietaire=self.soc, immatriculation="1", marque="A", modele="B")
        Vehicule.objects.create(proprietaire=self.soc, immatriculation="2", marque="A", modele="B")
        self.client.post(f"/clients/{self.soc.pk}/alertes/", {"motif": "Révision flotte"})
        self.assertEqual(Rappel.objects.filter(client=self.soc).count(), 2)


class EditionTests(Base):
    def test_edition_directe_et_journal(self):
        r = self.client.post(f"/modifier/client/{self.cli.pk}/telephone/", {"valeur": "0330000000"})
        self.assertEqual(r.status_code, 200)
        self.cli.refresh_from_db()
        self.assertEqual(self.cli.telephone, "0330000000")
        j = Journal.objects.get()
        self.assertEqual((j.ancienne, j.nouvelle), ("0341234567", "0330000000"))

    def test_edition_valeur_invalide(self):
        r = self.client.post(f"/modifier/vehicule/{self.v.pk}/kilometrage/", {"valeur": "abc"})
        self.assertContains(r, "erreur")
        self.v.refresh_from_db()
        self.assertEqual(self.v.kilometrage, 0)

    def test_champ_non_autorise(self):
        r = self.client.post(f"/modifier/client/{self.cli.pk}/type/", {"valeur": "societe"})
        self.assertEqual(r.status_code, 403)


class RolesTests(Base):
    def test_mecanicien_sans_argent(self):
        self.client.login(username="meca", password="secret123")
        self.assertEqual(self.client.get("/caisse/").status_code, 403)
        self.assertEqual(self.client.get("/depenses/").status_code, 403)
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x", mecanicien=self.meca)
        LigneOrdre.objects.create(ordre=o, designation="Cardan", prix_unitaire=450000)
        r = self.client.get(f"/atelier/{o.pk}/")
        self.assertNotContains(r, "450")
        o2 = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x")
        r = self.client.post(f"/modifier/ligne/{o2.pk}/prix_unitaire/", {"valeur": "1"})
        self.assertEqual(r.status_code, 403)

    def test_caisse_voit_argent(self):
        self.client.login(username="caisse", password="secret123")
        self.assertEqual(self.client.get("/caisse/").status_code, 200)
        self.assertEqual(self.client.get("/historique/").status_code, 403)

    def test_connexion_obligatoire(self):
        self.client.logout()
        self.assertEqual(self.client.get("/caisse/").status_code, 302)


class RechercheTests(Base):
    def test_recherche_globale(self):
        r = self.client.get("/recherche/?q=hilux", HTTP_HX_REQUEST="true")
        self.assertContains(r, "1234TBA")
        r = self.client.get("/recherche/?q=caisse", HTTP_HX_REQUEST="true")
        self.assertContains(r, "/caisse/")
        r = self.client.get("/recherche/?q=0341", HTTP_HX_REQUEST="true")
        self.assertContains(r, "Rakoto")


import datetime as dt  # noqa: E402

from django.utils import timezone  # noqa: E402

from .models import Entretien, Systeme  # noqa: E402
from .services import generer_alertes_entretien  # noqa: E402


class CarnetTests(Base):
    def _ordre(self, jours, km, systeme=None, **kw):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme=kw.pop("probleme", "x"),
                                           kilometrage=km, date_reception=timezone.now() - dt.timedelta(days=jours), **kw)
        if systeme:
            o.systemes.add(Systeme.objects.get(nom=systeme))
        return o

    def test_km_estime(self):
        self._ordre(400, 100000)
        self._ordre(100, 115000)          # 15 000 km en 300 jours = 50 km/jour
        self.assertAlmostEqual(self.v.km_par_jour(), 50, delta=0.1)
        self.assertAlmostEqual(self.v.km_estime(), 120000, delta=100)

    def test_alerte_entretien_par_km(self):
        self._ordre(400, 100000)
        o = self._ordre(100, 115000)
        Entretien.objects.create(vehicule=self.v, designation="Vidange", ordre=o, fait_le=o.date_reception.date(),
                                 fait_km=115000, prochain_km=120500)   # estimé ≈ 120 000 → « bientôt »
        self.assertEqual(generer_alertes_entretien(), 1)
        self.assertEqual(generer_alertes_entretien(), 0)               # pas de doublon
        r = Rappel.objects.get()
        self.assertIn("Vidange", r.motif)

    def test_alerte_entretien_par_date(self):
        Entretien.objects.create(vehicule=self.v, designation="Liquide de frein", fait_le=timezone.localdate() - dt.timedelta(days=700),
                                 prochaine_date=timezone.localdate() - dt.timedelta(days=5))
        self.assertEqual(generer_alertes_entretien(), 1)

    def test_entretien_remplace_ancien_et_ferme_alerte(self):
        e1 = Entretien.objects.create(vehicule=self.v, designation="Vidange", fait_le=timezone.localdate() - dt.timedelta(days=400),
                                      prochaine_date=timezone.localdate() - dt.timedelta(days=1))
        generer_alertes_entretien()
        Entretien.objects.create(vehicule=self.v, designation="vidange", fait_le=timezone.localdate(),
                                 prochaine_date=timezone.localdate() + dt.timedelta(days=180))
        e1.refresh_from_db()
        self.assertFalse(e1.actif)
        self.assertEqual(Rappel.objects.get().statut, "annule")

    def test_formulaire_entretien_depuis_reparation(self):
        o = self._ordre(0, 80000)
        self.client.post(f"/vehicules/{self.v.pk}/entretien/", {"ordre": o.pk, "autre": "Vidange huile moteur",
                                                              "fait_le": timezone.localdate().isoformat(), "fait_km": 80000,
                                                              "prochain_km": 85000,
                                                              "prochaine_date": "2027-05-20"})
        e = Entretien.objects.get()
        self.assertEqual((e.prochain_km, e.ordre, str(e.prochaine_date)), (85000, o, "2027-05-20"))


class RecidiveTests(Base):
    def test_meme_partie_et_piece_deja_changee(self):
        a = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Claquement", kilometrage=100000,
                                           date_reception=timezone.now() - dt.timedelta(days=60))
        a.systemes.add(Systeme.objects.get(nom="Train avant"))
        LigneOrdre.objects.create(ordre=a, designation="Rotule de direction gauche", prix_unitaire=1)
        b = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Claquement encore", kilometrage=103000)
        b.systemes.add(Systeme.objects.get(nom="Train avant"))
        LigneOrdre.objects.create(ordre=b, designation="rotule de direction gauche", prix_unitaire=1)
        ant = b.antecedents()
        self.assertEqual(ant["meme_partie"][0]["km"], 3000)
        self.assertEqual(len(ant["pieces"]), 1)
        self.assertEqual(self.v.problemes_recurrents()[0][0].nom, "Train avant")
        r = self.client.get(f"/atelier/{b.pk}/")
        self.assertContains(r, "Même partie déjà réparée")
        self.assertContains(r, "Pièce déjà changée")

    def test_travaux_refuses_rappeles(self):
        a = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange",
                                           travaux_refuses="Amortisseurs avant usés", risque="Usure des pneus",
                                           date_reception=timezone.now() - dt.timedelta(days=30))
        self.client.post(f"/atelier/{a.pk}/statut/", {"statut": "livre", "date_relance_refus": "2027-01-15"})
        self.assertEqual(str(Rappel.objects.get(motif__contains="Amortisseurs").date_prevue), "2027-01-15")
        b = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Bruit")
        self.assertContains(self.client.get(f"/atelier/{b.pk}/"), "Amortisseurs avant usés")

    def test_lien_avec_reparation_precedente(self):
        a = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Fuite radiateur non réparée",
                                           date_reception=timezone.now() - dt.timedelta(days=30))
        b = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Surchauffe moteur")
        self.client.post(f"/atelier/{b.pk}/lien/", {"lie_a": a.pk, "nature_lien": "non_repare"})
        b.refresh_from_db()
        self.assertEqual((b.lie_a, b.nature_lien), (a, "non_repare"))
        self.assertContains(self.client.get(f"/atelier/{a.pk}/"), "Une réparation suivante est liée")


class ReceptionTests(Base):
    def test_reception_nouveau_vehicule_et_client_en_un_ecran(self):
        r = self.client.post("/atelier/reception/", {
            "immatriculation": "9999 tbb", "marque": "Nissan", "modele": "Navara", "categorie": "voiture",
            "client_nom": "Randria", "client_type": "particulier", "client_telephone": "0340000000",
            "kilometrage": 50000, "probleme": "Freins", "systemes": [Systeme.objects.get(nom="Freins").pk]})
        o = OrdreReparation.objects.get()
        self.assertRedirects(r, o.get_absolute_url())
        self.assertEqual((o.vehicule.immatriculation, o.client.nom, o.kilometrage), ("9999TBB", "Randria", 50000))
        self.assertEqual(o.systemes.get().nom, "Freins")

    def test_reception_vehicule_connu_affiche_historique(self):
        OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange ancienne")
        r = self.client.get("/atelier/reception/vehicule/?immatriculation=1234 TBA")
        self.assertContains(r, "Véhicule connu")
        self.assertContains(r, "Vidange ancienne")

    def test_impaye_cree_rappel(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x")
        LigneOrdre.objects.create(ordre=o, designation="Pièce", prix_unitaire=100000)
        self.client.post(f"/atelier/{o.pk}/statut/", {"statut": "livre", "date_relance_paiement": "2027-01-05"})
        self.assertEqual(str(Rappel.objects.get(motif__startswith="Facture impayée").date_prevue), "2027-01-05")

    def test_chrono(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x")
        self.client.post(f"/atelier/{o.pk}/chrono/")
        self.assertEqual(o.pointages.filter(fin__isnull=True).count(), 1)
        self.client.post(f"/atelier/{o.pk}/chrono/")
        self.assertEqual(o.pointages.filter(fin__isnull=True).count(), 0)

    def test_campagne_et_inactifs(self):
        self.v.annee = 2010
        self.v.save()
        self.client.post("/vehicules/?age=5", {"motif": "Offre courroie"})
        self.assertEqual(Rappel.objects.filter(motif="Offre courroie").count(), 1)
        r = self.client.get("/alertes/?vue=inactifs")
        self.assertContains(r, "Rakoto")


class DatesChoisiesTests(Base):
    def test_reporter_a_une_date_choisie(self):
        r = Rappel.objects.create(client=self.cli, motif="Vidange", date_prevue=timezone.localdate())
        self.client.post(f"/alertes/{r.pk}/", {"action": "reporter", "date": "2027-03-01"})
        r.refresh_from_db()
        self.assertEqual(str(r.date_prevue), "2027-03-01")

    def test_modifier_date_de_retour_entretien(self):
        e = Entretien.objects.create(vehicule=self.v, designation="Vidange", fait_le=timezone.localdate(),
                                     prochaine_date=timezone.localdate() + dt.timedelta(days=100))
        self.client.post(f"/modifier/entretien/{e.pk}/prochaine_date/", {"valeur": "2027-06-30"})
        e.refresh_from_db()
        self.assertEqual(str(e.prochaine_date), "2027-06-30")


class ContactsTests(Base):
    def setUp(self):
        super().setUp()
        self.cli.facebook = "rakoto.jean"
        self.cli.email = "rakoto@example.com"
        self.cli.canal_prefere = "facebook"
        self.cli.save()
        self.r = Rappel.objects.create(client=self.cli, motif="Vidange", date_prevue=timezone.localdate())

    def test_boutons_de_contact(self):
        r = self.client.get("/alertes/")
        for attendu in ["tel:0341234567", "sms:0341234567", "wa.me/261341234567", "m.me/rakoto.jean", "mailto:rakoto@example.com",
                        "Copier le message"]:
            self.assertContains(r, attendu)

    def test_contact_joint_ferme_alerte(self):
        from .models import ContactClient
        self.client.post(f"/alertes/{self.r.pk}/contact/", {"canal": "appel", "resultat": "joint", "note": "Vient lundi"})
        self.r.refresh_from_db()
        self.assertEqual(self.r.statut, "contacte")
        self.assertEqual(ContactClient.objects.get().note, "Vient lundi")
        self.assertContains(self.client.get(f"/clients/{self.cli.pk}/"), "Vient lundi")

    def test_pas_de_reponse_garde_alerte_a_nouvelle_date(self):
        self.client.post(f"/alertes/{self.r.pk}/contact/", {"canal": "sms", "resultat": "pas_repondu", "date": "2027-02-02"})
        self.r.refresh_from_db()
        self.assertEqual((self.r.statut, str(self.r.date_prevue)), ("a_faire", "2027-02-02"))



class PremierDemarrageTests(TestCase):
    def test_le_client_cree_son_compte(self):
        User.objects.create_user("mecano", password="x12345678")   # ex. données d'exemple chargées avant
        self.assertRedirects(self.client.get("/"), "/premier-demarrage/", fetch_redirect_response=False)
        r = self.client.post("/premier-demarrage/", {"g-nom": "CAR SERVICE PLUS", "g-telephone": "034 00 000 00", "g-nif": "123", "g-prochain_numero_facture": 18,
                                                     "u-username": "patron", "u-password1": "Garage-2026!x", "u-password2": "Garage-2026!x"})
        self.assertRedirects(r, "/", fetch_redirect_response=False)
        u = User.objects.get(username="patron")
        self.assertTrue(u.is_superuser)
        self.assertEqual(self.client.get("/").status_code, 200)
        self.client.logout()
        self.assertRedirects(self.client.get("/premier-demarrage/"), "/connexion/", fetch_redirect_response=False)



class FactureGarageTests(Base):
    def test_montant_en_lettres(self):
        from .lettres import montant_en_lettres
        self.assertEqual(montant_en_lettres(2050000), "Deux millions cinquante mille ariary")
        self.assertEqual(montant_en_lettres(11672640), "Onze millions six cent soixante-douze mille six cent quarante ariary")
        self.assertEqual(montant_en_lettres(80), "Quatre-vingts ariary")
        self.assertEqual(montant_en_lettres(71), "Soixante et onze ariary")

    def test_forfait_lignes_incluses_et_numero(self):
        from .models import Parametres
        p = Parametres.get()
        p.prochain_numero_facture = 18
        p.save()
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Restauration", forfait=2050000)
        LigneOrdre.objects.create(ordre=o, designation="Réparation et restauration complet", prix_unitaire=0)
        LigneOrdre.objects.create(ordre=o, designation="Transport", prix_unitaire=0)
        self.assertEqual(o.total, 2050000)
        r = self.client.get(f"/atelier/{o.pk}/imprimer/?doc=facture")
        self.assertContains(r, "FAC-000018")          # page « Établir la facture »
        self.client.post(f"/atelier/{o.pk}/facture/")
        o.refresh_from_db()
        self.assertEqual(o.numero_facture, "FAC-000018")
        self.client.post(f"/atelier/{o.pk}/facture/")  # deuxième clic : le numéro ne change pas
        o.refresh_from_db()
        self.assertEqual(o.numero_facture, "FAC-000018")
        self.assertEqual(Parametres.get().prochain_numero_facture, 19)
        r = self.client.get(f"/atelier/{o.pk}/imprimer/?doc=facture")
        self.assertContains(r, "inclus")
        self.assertContains(r, "Deux millions cinquante mille ariary")
        self.assertContains(r, self.cli.code)

    def test_tva_si_reglee(self):
        from .models import Parametres
        p = Parametres.get()
        p.taux_tva = 20
        p.save()
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x")
        LigneOrdre.objects.create(ordre=o, designation="Couple conique", prix_unitaire=9727200)
        self.assertEqual((o.montant_tva, o.total), (1945440, 11672640))

    def test_etat_de_depense(self):
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x")
        Depense.objects.create(ordre=o, montant=80000, motif="Achat batterie moto", avec_facture=False)
        Depense.objects.create(ordre=o, montant=150000, motif="Transport", avec_facture=False)
        r = self.client.get(f"/atelier/{o.pk}/imprimer/?doc=depenses")
        self.assertContains(r, "ÉTAT DE DÉPENSE")
        self.assertContains(r, "Deux cent trente mille ariary")


class NomUtilisateurTests(TestCase):
    def test_espace_message_clair(self):
        r = self.client.post("/premier-demarrage/", {"g-nom": "CAR SERVICE PLUS", "g-prochain_numero_facture": 18,
                                                     "u-username": "Mr-Tahirsoa Admin1.8", "u-password1": "Garage-2026!x",
                                                     "u-password2": "Garage-2026!x"})
        self.assertContains(r, "Pas d&#x27;espace dans le nom d&#x27;utilisateur")
        self.assertFalse(User.objects.exists())


@override_settings(MEDIA_ROOT=MEDIA)
class DonneesTests(Base):
    def setUp(self):
        super().setUp()
        import tempfile as _t
        from pathlib import Path as _P
        from . import donnees as D
        self._dossier = D.DOSSIER
        D.DOSSIER = _P(_t.mkdtemp())

    def tearDown(self):
        from . import donnees as D
        shutil.rmtree(D.DOSSIER, ignore_errors=True)
        D.DOSSIER = self._dossier

    def test_page_reservee_au_patron(self):
        self.assertEqual(self.client.get("/donnees/").status_code, 200)
        self.client.login(username="caisse", password="secret123")
        self.assertEqual(self.client.get("/donnees/").status_code, 403)

    def test_exports_csv(self):
        OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange")
        Paiement.objects.create(montant=5000, libelle="x")
        for q in ("clients", "vehicules", "reparations", "caisse"):
            r = self.client.get(f"/donnees/?exporter={q}")
            self.assertEqual(r.status_code, 200, q)
            self.assertIn("attachment", r["Content-Disposition"])
        self.assertIn("1234TBA", self.client.get("/donnees/?exporter=vehicules").content.decode("utf-8"))

    def test_import_clients_et_vehicules(self):
        csv_c = "Type;Nom;Téléphone\nSociété;Garage Ami;0340000001\nParticulier;Rakoto;0341234567\n".encode("cp1252")
        r = self.client.post("/donnees/", {"action": "importer_clients",
                                          "fichier": SimpleUploadedFile("c.csv", csv_c, content_type="text/csv")}, follow=True)
        self.assertContains(r, "1 ligne(s) importée(s)")          # Rakoto existe déjà
        self.assertEqual(Client.objects.get(nom="Garage Ami").type, "societe")
        csv_v = "Immatriculation;Marque;Modèle;Année;Propriétaire\n9999 TBB;Nissan;Navara;2017;Garage Ami\n1234 TBA;Toyota;Hilux;;Rakoto\n"
        r = self.client.post("/donnees/", {"action": "importer_vehicules",
                                          "fichier": SimpleUploadedFile("v.csv", csv_v.encode("utf-8-sig"), content_type="text/csv")}, follow=True)
        self.assertContains(r, "1 ligne(s) importée(s)")
        self.assertEqual(Vehicule.objects.get(immatriculation="9999TBB").proprietaire.nom, "Garage Ami")

    def test_sauvegarde_puis_restauration(self):
        """Mécanisme complet sur une base SQLite séparée (la base de test Django reste intacte)."""
        import sqlite3 as sq
        import tempfile as _t
        from pathlib import Path as _P
        from unittest import mock
        from . import donnees as D
        base = _P(_t.mkdtemp()) / "base.sqlite3"
        with sq.connect(base) as c:
            c.execute("CREATE TABLE garage_client (id INTEGER PRIMARY KEY, nom TEXT)")
            c.execute("INSERT INTO garage_client (nom) VALUES ('Rakoto'), ('Rasoa')")
        c.close()
        with mock.patch.dict(D.settings.DATABASES["default"], {"NAME": base}), \
                mock.patch.object(D.connection, "close", lambda: None):
            f = D.creer_sauvegarde()
            self.assertTrue(f and f.exists())
            with sq.connect(base) as c:
                c.execute("DELETE FROM garage_client")
            c.close()
            with open(f, "rb") as z:
                D.restaurer(z)
        with sq.connect(base) as c:
            self.assertEqual(c.execute("SELECT count(*) FROM garage_client").fetchone()[0], 2)
        c.close()
        self.assertTrue(list((D.DOSSIER / "avant_restauration").glob("*.zip")))

    def test_restauration_refuse_mauvais_fichier(self):
        import io as _io, zipfile as _z
        buf = _io.BytesIO()
        with _z.ZipFile(buf, "w") as z:
            z.writestr("autre.txt", "x")
        r = self.client.post("/donnees/", {"action": "restaurer", "confirmer": "RESTAURER",
                                          "fichier": SimpleUploadedFile("x.zip", buf.getvalue())}, follow=True)
        self.assertContains(r, "pas une sauvegarde CAR PLUS")
        r = self.client.post("/donnees/", {"action": "restaurer", "confirmer": "non",
                                          "fichier": SimpleUploadedFile("x.zip", buf.getvalue())}, follow=True)
        self.assertContains(r, "tapez le mot RESTAURER")


class ExcelTests(Base):
    def setUp(self):
        super().setUp()
        import tempfile as _t
        from pathlib import Path as _P
        from . import donnees as D
        self._dossier = D.DOSSIER
        D.DOSSIER = _P(_t.mkdtemp())

    def tearDown(self):
        from . import donnees as D
        shutil.rmtree(D.DOSSIER, ignore_errors=True)
        D.DOSSIER = self._dossier

    def _xlsx(self, lignes):
        import io as _io
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active
        for l in lignes:
            ws.append(l)
        b = _io.BytesIO(); wb.save(b)
        return b.getvalue()

    def test_acces_caisse_oui_mecanicien_non(self):
        self.client.login(username="caisse", password="secret123")
        self.assertEqual(self.client.get("/excel/").status_code, 200)
        self.client.login(username="meca", password="secret123")
        self.assertEqual(self.client.get("/excel/").status_code, 403)

    def test_exports_xlsx(self):
        import io as _io
        from openpyxl import load_workbook
        OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="Vidange")
        Paiement.objects.create(montant=5000, libelle="x")
        for q in ("clients", "vehicules", "reparations", "caisse", "depenses"):
            r = self.client.get(f"/excel/?exporter={q}")
            self.assertEqual(r.status_code, 200, q)
            self.assertIn(".xlsx", r["Content-Disposition"])
            load_workbook(_io.BytesIO(r.content))
        wb = load_workbook(_io.BytesIO(self.client.get("/excel/?exporter=vehicules").content))
        valeurs = [c for l in wb.active.iter_rows(values_only=True) for c in l]
        self.assertIn("1234TBA", valeurs)

    def test_modele_puis_import_xlsx(self):
        import io as _io
        from openpyxl import load_workbook
        r = self.client.get("/excel/?modele=clients")
        self.assertEqual(r.status_code, 200)
        load_workbook(_io.BytesIO(r.content))
        f = self._xlsx([["Type", "Nom", "Téléphone"], ["Société", "Transport Mada", "0340000002"], ["Particulier", "Rakoto", "0341234567"]])
        r = self.client.post("/excel/", {"action": "importer_clients", "fichier": SimpleUploadedFile("c.xlsx", f)}, follow=True)
        self.assertContains(r, "1 ligne(s) importée(s)")
        self.assertEqual(Client.objects.get(nom="Transport Mada").type, "societe")
        f = self._xlsx([["Immatriculation", "Marque", "Modèle", "Année", "Propriétaire"], ["5555 TBC", "Mazda", "BT-50", 2019, "Transport Mada"]])
        r = self.client.post("/excel/", {"action": "importer_vehicules", "fichier": SimpleUploadedFile("v.xlsx", f)}, follow=True)
        self.assertContains(r, "1 ligne(s) importée(s)")
        self.assertEqual(Vehicule.objects.get(immatriculation="5555TBC").annee, 2019)

    def test_aller_retour_sans_doublon(self):
        contenu = self.client.get("/excel/?exporter=clients").content
        avant = Client.objects.count()
        r = self.client.post("/excel/", {"action": "importer_clients", "fichier": SimpleUploadedFile("c.xlsx", contenu)}, follow=True)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Client.objects.count(), avant)


class FactureFinitionsTests(Base):
    def test_million_d_ariary(self):
        from .lettres import montant_en_lettres as m
        self.assertEqual(m(1000000), "Un million d'ariary")
        self.assertEqual(m(2500000), "Deux millions cinq cent mille ariary")

    def test_nb_reste_en_lettres_et_facture_payee(self):
        from .models import Parametres
        p = Parametres.get(); p.rib = "00011 00000 123"; p.banque = "MCB"; p.save()
        o = OrdreReparation.objects.create(vehicule=self.v, client=self.cli, probleme="x", forfait=180000)
        o.etablir_facture()
        Paiement.objects.create(ordre=o, montant=100000, libelle="Acompte")
        r = self.client.get(f"/atelier/{o.pk}/imprimer/")
        self.assertContains(r, "MGA soit : « Quatre-vingt mille ariary »")
        Paiement.objects.create(ordre=o, montant=80000, libelle="Solde")
        r = self.client.get(f"/atelier/{o.pk}/imprimer/")
        self.assertContains(r, "FACTURE PAYÉE")
        self.assertNotContains(r, "Veuillez nous transférer")


class ClasseurTests(Base):
    """Import du classeur Excel complet du garage (toutes les feuilles)."""
    def setUp(self):
        super().setUp()
        import tempfile as _t
        from pathlib import Path as _P
        from . import donnees as D
        self._dossier = D.DOSSIER
        D.DOSSIER = _P(_t.mkdtemp())

    def tearDown(self):
        from . import donnees as D
        shutil.rmtree(D.DOSSIER, ignore_errors=True)
        D.DOSSIER = self._dossier

    def _classeur(self):
        import datetime as dt
        import io as _io
        from openpyxl import Workbook
        wb = Workbook(); ws = wb.active; ws.title = "CLIENTS"
        ws.append(["N°", "ID Client", "Date création", "Type", "Civilité", "Nom", "Prénom", "Téléphone", "WhatsApp", "Ville", "Statut"])
        ws.append([1, "CLI-000050", dt.datetime(2026, 7, 3), "Particulier", "M.", "Christ", "Bokossy", "034 86 919 38", None, "Antananarivo", "Actif"])
        ws.append([2, "CLI-000051", dt.datetime(2026, 7, 27), "Société", "M", "Africa Mobile ", None, 341118002, None, "Antananarivo", "Actif"])
        ws = wb.create_sheet("VÉHICULES")
        ws.append(["N°", "ID Véhicule", "Client", "Immatriculation", "Marque", "Modèle", "Année", "VIN", "Kilométrage", "Carburant", "Boîte", "Statut"])
        ws.append([1, "VIH-000006", "Christ Bokossy", None, "DONGFENG ", "FENGXING", None, "LGJE5FE03JM621601", None, "Essence", "Automatique", "Livré"])
        ws.append([2, "VIH-000007", "Africa Mobile  ", "5245TCA", "ISUZU", "NPS6SN", None, "JAANPS71HN7100272", None, "Diesel", "Manuelle", "Livré"])
        ws = wb.create_sheet("ORDRES")
        ws.append(["N° OR", "Date entrée", "Heure entrée", "Date prévue", "Heure prévue", "Statut", "Mécanicien", "Client", "Téléphone",
                   "WhatsApp", "Véhicule", "Immat.", "Marque", "Modèle", "Année", "VIN", "KM entrée", "Carburant"])
        ws.append([6, None, None, dt.datetime(2026, 7, 7), None, "Livré", "Vazah/Deni", "Christ Bokossy", None, None, None, 0,
                   "DONGFENG ", "FENGXING", 0, "LGJE5FE03JM621601", None, "Essence"])
        ws.append([7, "28/07/206", None, dt.datetime(2026, 7, 31), None, "Pièces commandées", "José/Mily", "Africa Mobile  ", None, None,
                   None, "5245TCA", "ISUZU", "NPS6SN", 0, "JAANPS71HN7100272", None, "Diesel"])
        ws = wb.create_sheet("FACTURE")
        ws["C2"] = "ID Client :CLI-000051"; ws["C8"] = "VIN: JAANPS71HN7100272"; ws["A11"] = "FACTURE N°:FAC- 000021"
        ws["A12"] = "Date : 24/11/2026"
        for i, l in enumerate([["N°", "Désignation", "Qté", "PU", "Montant"], [1, "Main d'œuvre réparation", None, None, 800000],
                               [None, "boite vitesse"], [None, "Achat des pièces"], [None, "PNEU", 4, 565000, 2260000],
                               [None, "TOTAL", None, None, 3060000]], start=13):
            for j, v in enumerate(l):
                ws.cell(row=i, column=j + 1, value=v)
        ws = wb.create_sheet("ACHAT")
        ws.append(["N°", "Date", "Désignation", "Marque", "Référance", "Catégorie de l'outils", "Justification de l'achat",
                   "Fournisseur", "Quantité", "Prix Unitaire", "Total"])
        ws.append([1, "O1/O6/2026", "Combinaison ", None, None, "Mecanique", None, None, 2, 50000, 100000])
        ws.append([None, None, "TOTAL", None, None, None, None, None, None, None, 0])
        ws = wb.create_sheet("ETAT DE DEPENSE")
        ws["A13"] = "N°"
        ws.append([1, dt.datetime(2026, 8, 4), "Nourriture ", None, None, 1, 5000, 5000])
        ws.append([2, None, "Nourriture ", None, None, 1, 5000, 5000])
        ws.append([3, None, "Avance mec sur ISUZU(José/Mily)", None, None, 1, 30000, 30000])
        b = _io.BytesIO(); wb.save(b)
        return b.getvalue()

    def test_import_complet_et_relance_sans_doublon(self):
        from .models import Parametres
        p = Parametres.get(); p.prochain_numero_facture = 18; p.save()
        f = self._classeur()
        r = self.client.post("/excel/", {"action": "importer_classeur", "fichier": SimpleUploadedFile("base.xlsx", f)}, follow=True)
        self.assertContains(r, "Résultat de l")
        c = Client.objects.get(pk=50)
        self.assertEqual(c.nom, "Christ Bokossy")
        self.assertEqual(Client.objects.get(pk=51).telephone, "034 11 180 02")
        v = Vehicule.objects.get(vin="LGJE5FE03JM621601")
        self.assertTrue(v.immatriculation.startswith("SP-"))
        o6 = OrdreReparation.objects.get(numero="2026-00006")
        self.assertEqual((o6.statut, o6.date_livraison.date().isoformat()), ("livre", "2026-07-07"))
        o7 = OrdreReparation.objects.get(numero="2026-00007")
        self.assertEqual(o7.date_reception.date().isoformat(), "2026-07-28")
        self.assertEqual((o7.numero_facture, o7.total), ("FAC-000021", 3060000))
        self.assertEqual(o7.lignes.filter(prix_unitaire=0).count(), 1)          # « boite vitesse » = inclus
        self.assertEqual(Parametres.get().prochain_numero_facture, 22)
        self.assertEqual(Depense.objects.filter(motif="Nourriture").count(), 2)  # 2 repas le même jour = 2 dépenses
        self.assertEqual(Depense.objects.get(motif__startswith="Avance").ordre, o7)
        self.assertEqual(Depense.objects.get(motif__startswith="Combinaison").date.date().isoformat(), "2026-06-01")
        avant = (Client.objects.count(), Vehicule.objects.count(), OrdreReparation.objects.count(), Depense.objects.count())
        self.client.post("/excel/", {"action": "importer_classeur", "fichier": SimpleUploadedFile("base.xlsx", f)})
        self.assertEqual(avant, (Client.objects.count(), Vehicule.objects.count(), OrdreReparation.objects.count(), Depense.objects.count()))

    def test_reserve_au_patron(self):
        self.client.login(username="caisse", password="secret123")
        r = self.client.post("/excel/", {"action": "importer_classeur", "fichier": SimpleUploadedFile("b.xlsx", self._classeur())})
        self.assertEqual(r.status_code, 403)
        self.assertEqual(OrdreReparation.objects.count(), 0)


# ---------------------------------------------------------------- gestion financière (classeur « Gestion financière »)
class GestionFinanciereTests(Base):
    """Écrans et calculs repris du classeur Excel du garage, import / export sans doublon."""
    def setUp(self):
        super().setUp()
        import tempfile as _t
        from pathlib import Path as _P
        from . import donnees as D
        self._dossier = D.DOSSIER
        D.DOSSIER = _P(_t.mkdtemp())

    def tearDown(self):
        from . import donnees as D
        shutil.rmtree(D.DOSSIER, ignore_errors=True)
        D.DOSSIER = self._dossier

    def _classeur_rempli(self):
        import datetime as dt
        from openpyxl import load_workbook
        from .excel_finance import MODELE
        wb = load_workbook(MODELE)
        D = dt.datetime

        def ligne(f, r, vals):
            for j, v in enumerate(vals, start=1):
                if v is not None:
                    wb[f].cell(r, j).value = v
        ligne("Achats", 5, ["", D(2026, 12, 1), "Auto Pièces", "0341234567", "Filtre", "FA-77", 4, 12000, None, "Espèces", "Payé"])
        ligne("Achats", 6, ["", D(2026, 12, 2), "Pneus Tana", "", "Pneu", "PT-9", 2, 180000, None, "Mobile Money", "Partiellement payé"])
        ligne("Recettes", 5, ["", D(2026, 12, 3), "Rakoto", "", "Vidange", "Entretien périodique", "Espèces", 60000])
        ligne("Recettes", 6, ["", D(2026, 12, 4), "Rabe", "", "Diagnostic", "Diagnostic", "Mobile Money", 30000, "MV123"])
        ligne("Dépenses", 5, ["", D(2026, 12, 5), "JIRAMA", "Électricité / Eau", "Électricité", "J-55", "Espèces", 45000])
        ligne("Dépenses", 6, ["", D(2026, 12, 6), "Agence", "Assurance garage", "Assurance", "", "Virement bancaire", 100000])
        ligne("Factures", 5, ["PT-9", D(2026, 12, 2), D(2026, 12, 10), "Fournisseur", "Pneus Tana", "", 360000, 100000])
        ligne("Paiements", 5, ["", D(2026, 12, 3), "Reçu", "Rakoto", "", "Espèces", 60000, "Caisse"])      # = la recette
        ligne("Paiements", 6, ["", D(2026, 12, 8), "Payé", "Pneus Tana", "PT-9", "Mobile Money", 100000, "Mobile Money"])
        ligne("Caisse", 5, [D(2026, 12, 1), "", "Solde initial", "Apport", 500000])
        ligne("Caisse", 6, [D(2026, 12, 1), "", "Achat filtres", "Autre", None, 48000])
        ligne("Caisse", 7, [D(2026, 12, 3), "", "Vidange Rakoto", "Encaissement", 60000])               # = la recette
        ligne("Caisse", 8, [D(2026, 12, 5), "", "JIRAMA", "Autre", None, 45000])                        # = la dépense
        ligne("Caisse", 9, [D(2026, 12, 7), "", "Retrait patron", "Retrait", None, 20000])
        b = io.BytesIO(); wb.save(b); b.seek(0)
        return b

    def test_import_classeur_memes_totaux_que_l_excel(self):
        from .finance import indicateurs
        from .models import Facture
        f = self._classeur_rempli(); f.name = "gf.xlsx"
        r = self.client.post("/excel/", {"action": "importer_classeur", "fichier": f})
        self.assertEqual(r.status_code, 302)
        k = indicateurs({"periode": "tout"})
        self.assertEqual((k["recettes"], k["depenses"], k["achats"], k["solde_net"]), (90000, 145000, 408000, -55000))
        self.assertEqual((k["a_payer"], k["caisse"], k["payes"]), (260000, 447000, 100000))
        self.assertEqual(Facture.objects.get(numero="PT-9").statut, "Partiellement payée")
        # relancer l'import : rien n'est ajouté deux fois
        from .classeur import importer_classeur
        rap = importer_classeur(self._classeur_rempli(), self.patron)
        self.assertEqual(sum(c for _, c, _ in rap.lignes), 0)

    def test_export_puis_reimport_sans_doublon(self):
        from openpyxl import load_workbook
        from .classeur import importer_classeur
        from .excel_finance import exporter_finance
        from .finance import indicateurs
        importer_classeur(self._classeur_rempli(), self.patron)
        avant = indicateurs({"periode": "tout"})
        r = self.client.get("/excel/?exporter=gestion_financiere")
        self.assertEqual(r.status_code, 200)
        wb = load_workbook(io.BytesIO(r.content))
        self.assertEqual(wb["Tableau de bord"]["B4"].value, "=SUM(Recettes!H5:H304)")       # formules de l'Excel gardées
        self.assertTrue(wb["Achats"]["A5"].value.startswith("ACH-"))
        rap = importer_classeur(io.BytesIO(exporter_finance()), self.patron)
        self.assertEqual(sum(c for _, c, _ in rap.lignes), 0)
        apres = indicateurs({"periode": "tout"})
        for x in ("recettes", "depenses", "achats", "a_payer", "caisse", "payes"):
            self.assertEqual(avant[x], apres[x], x)

    def test_achat_paye_cree_le_paiement_et_sort_de_la_caisse(self):
        from .finance import solde_caisse
        from .models import Achat
        jour = timezone.localdate().isoformat()
        self.client.post("/finance/caisse/", {"date": jour, "libelle": "Solde initial", "categorie": "Apport", "entree": "100000", "sortie": "0"})
        self.client.post("/finance/achats/nouveau/", {"date": jour, "fournisseur": "AP", "designation": "Filtre", "quantite": "2",
                                                      "prix_unitaire": "15000", "mode": "especes", "statut_saisi": "Payé"})
        a = Achat.objects.get()
        self.assertEqual((a.total, a.statut, a.reste, a.paiements.count()), (30000, "Payé", 0, 1))
        self.assertEqual(solde_caisse(), 70000)
        self.client.post("/finance/achats/nouveau/", {"date": jour, "fournisseur": "PT", "designation": "Pneu", "quantite": "1",
                                                      "prix_unitaire": "200000", "mode": "mobile", "statut_saisi": "Partiellement payé",
                                                      "acompte": "50000"})
        b = Achat.objects.get(fournisseur="PT")
        self.assertEqual((b.statut, b.reste), ("Partiellement payé", 150000))
        self.client.post(f"/finance/achats/{b.pk}/", {"action": "payer", "montant": "150000", "date": jour, "mode": "mobile"})
        self.assertEqual(Achat.objects.get(pk=b.pk).statut, "Payé")
        self.assertEqual(solde_caisse(), 70000)                 # Mobile Money : la caisse espèces ne bouge pas

    def test_pages_et_acces(self):
        for url in ["/finance/", "/finance/?periode=mois", "/finance/achats/", "/finance/achats/nouveau/", "/finance/recettes/",
                    "/finance/recettes/nouvelle/", "/finance/paiements/", "/finance/paiements/nouveau/", "/finance/factures/",
                    "/finance/factures/nouvelle/", "/finance/caisse/", "/finance/listes/", "/excel/?modele=gestion_financiere"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        self.client.login(username="caisse", password="secret123")
        self.assertEqual(self.client.get("/finance/").status_code, 200)
        self.assertEqual(self.client.get("/finance/listes/").status_code, 403)
        self.client.login(username="meca", password="secret123")
        self.assertEqual(self.client.get("/finance/").status_code, 403)

    def test_cases_vides_et_ancienne_categorie(self):
        from .finance import solde_caisse
        from .models import ANCIENNES_CATEGORIES
        jour = timezone.localdate().isoformat()
        r = self.client.post("/finance/caisse/", {"date": jour, "libelle": "Solde initial", "categorie": "Apport", "entree": "500000", "sortie": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(solde_caisse(), 500000)
        r = self.client.post("/finance/factures/nouvelle/", {"type": "Fournisseur", "numero": "LUB-1", "date_emission": jour, "tiers": "H",
                                                             "montant": "150000", "montant_paye_saisi": ""})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(ANCIENNES_CATEGORIES["divers"], "Autres")


class DemoTests(TestCase):
    """Démonstration (application en ligne) : entrée sans mot de passe, données d'exemple, sortie qui ne laisse rien."""
    def setUp(self):
        from django.core.management import call_command
        call_command("initialiser", verbosity=0)

    @override_settings(DEMO=False, NAVIGATEUR=False)
    def test_demo_inaccessible_dans_le_vrai_logiciel(self):
        self.assertEqual(self.client.get("/demo/entrer/").status_code, 404)
        self.assertNotIn("Essayer la démo", self.client.get("/connexion/").content.decode())

    def test_entree_donnees_et_sortie(self):
        from django.test import override_settings
        with override_settings(DEMO=True, NAVIGATEUR=True, SYNCHRO=False):
            r = self.client.get("/demo/entrer/")
            self.assertEqual(r.status_code, 302)
            page = self.client.get("/").content.decode()
            self.assertIn("MODE DÉMO", page)
            self.assertIn("Quitter la démo", page)
            for url in ("/finance/", "/finance/achats/", "/finance/caisse/", "/clients/", "/excel/"):
                self.assertEqual(self.client.get(url).status_code, 200, url)
            r = self.client.post("/deconnexion/")
            self.assertIn("window.top.location.replace", r.content.decode())
            self.assertEqual(self.client.get("/").status_code, 302)
        with override_settings(NAVIGATEUR=True):
            self.assertIn("Essayer la démo", self.client.get("/connexion/").content.decode())


class FormatDateTests(TestCase):
    def test_champ_date_au_format_annee_mois_jour(self):
        import re
        from django.utils import timezone
        from .finance import MouvementForm
        html = str(MouvementForm(initial={"date": timezone.localdate()})["date"])
        self.assertRegex(html, r'value="\d{4}-\d{2}-\d{2}"')
