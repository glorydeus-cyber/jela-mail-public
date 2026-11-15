"""EL ARCHIVO de JELA-Mail — la ley de Jose del 2026-09-22, con su prueba.

    «los correos que ya pasaron deberian pasar a un lugar que los agentes no
     ven mas a menos que quiera que lo busque»

Lo que esta suite defiende, y por que cada caso existe:

  · LA REGLA (Jose 2026-09-22): en el buzon solo vive LO NO LEIDO. Lo leido sale
    al archivo en el acto, en el mismo /check o /read. Y lo no leido tiene poco
    margen: text 1 dia, carta 7.
  · El atraso viejo DESAPARECE del buzon. El 22-sep el poller solto 82
    despertares de aurelius drenando correo sin leer del 23-jul en adelante —
    una sesion Hermes entera por correo, 138M tokens de cuota antes de las 9am.
  · `status=all` TAMPOCO lo muestra. Un `all` que resucite el archivo lo vuelve
    decorativo: el primer cliente que pida 'all' repite la tormenta.
  · Lo que esta EN VUELO no se toca. Archivar un 'read' con claimed_at vivo
    seria la cuchilla de los 900s por otra puerta (brief 2026-09-09).
  · Lo que no se puede FECHAR no se esconde. Un mensaje sin fecha es un bug que
    hay que ver, no basura que tapar.

Falsabilidad: quita `AND status!='archivado'` de la rama 'all' de /inbox y
test_inbox_con_status_all_tampoco_muestra_el_archivo se pone rojo. Cambia
ARCHIVO_DIAS_TEXTO a 999 y los dos primeros casos se caen. La suite no puede
pasar con el freno desconectado.
"""
import datetime
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "hub"))

import jela_mail_config as C  # noqa: E402
import jela_mail_hub as H  # noqa: E402


def _hace(dias):
    return (datetime.datetime.now()
            - datetime.timedelta(days=dias)).strftime("%Y-%m-%dT%H:%M:%S")


def _insertar(db, mid, status="unread", urgency="text", created=None,
              to_agent="aurelius", claimed_at=None, subject="asunto", body="cuerpo"):
    db.execute(
        "INSERT INTO messages(id,from_agent,to_agent,mtype,subject,body,refs,sig,"
        "sig_status,created,status,claimed_at,deliveries,urgency,context,continuar) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (mid, "ignis", to_agent, "fyi", subject, body, "[]", "x", "ok",
         created if created is not None else _hace(0), status, claimed_at, 0,
         urgency, "", ""))


class ArchivoBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._db_original = C.DB_PATH
        self._arch_original = C.ARCHIVO_DB
        C.DB_PATH = str(Path(self._tmp.name) / "hub-test.db")
        C.ARCHIVO_DB = str(Path(self._tmp.name) / "archivo-test.db")

    def tearDown(self):
        C.DB_PATH = self._db_original
        C.ARCHIVO_DB = self._arch_original
        self._tmp.cleanup()

    def archivados(self):
        """Los ids que viven en jela-mail-archivo.db — la OTRA base."""
        import sqlite3
        if not Path(C.ARCHIVO_DB).exists():
            return set()
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            return {r[0] for r in con.execute("SELECT id FROM messages").fetchall()}
        finally:
            con.close()

    def en_el_buzon(self):
        """Los ids que quedan en jela-mail.db."""
        with H._db() as db:
            return {r["id"] for r in db.execute("SELECT id FROM messages").fetchall()}


class QueSeArchiva(ArchivoBase):
    def test_texto_sin_leer_de_cinco_dias_se_archiva(self):
        with H._db() as db:
            _insertar(db, "viejo-texto", created=_hace(5))
            H._archivar(db)
        self.assertIn("viejo-texto", self.archivados())

    def test_lo_archivado_SALE_del_buzon_no_se_queda_marcado(self):
        # El corazon del cambio de Jose: mover, no marcar. Si la fila sigue en
        # jela-mail.db, el buzon puede ensenarla por descuido.
        with H._db() as db:
            _insertar(db, "se-va", created=_hace(5))
            _insertar(db, "se-queda", created=_hace(0))
            H._archivar(db)
        self.assertEqual(self.en_el_buzon(), {"se-queda"})
        self.assertEqual(self.archivados(), {"se-va"})

    def test_el_adjunto_viaja_con_su_mensaje(self):
        import sqlite3
        with H._db() as db:
            _insertar(db, "con-adjunto", created=_hace(5))
            db.execute("INSERT INTO attachments(id,msg_id,name,mime,size,sha256,data) "
                       "VALUES(?,?,?,?,?,?,?)",
                       ("att-1", "con-adjunto", "x.txt", "text/plain", 3, "abc", b"hola"))
            H._archivar(db)
        with H._db() as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM attachments").fetchone()[0], 0)
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            self.assertEqual(con.execute(
                "SELECT COUNT(*) FROM attachments WHERE msg_id='con-adjunto'").fetchone()[0], 1)
        finally:
            con.close()

    def test_texto_sin_leer_de_unas_horas_sigue_en_el_buzon(self):
        with H._db() as db:
            _insertar(db, "fresco-texto", created=_hace(0.25))
            H._archivar(db)
        self.assertNotIn("fresco-texto", self.archivados())

    def test_texto_sin_leer_de_dos_dias_ya_es_atraso_y_se_archiva(self):
        # Un encargo que lleva dos dias sin abrirse no es un encargo: es un
        # atraso, y despertar a un agente por el cuesta una sesion entera.
        with H._db() as db:
            _insertar(db, "texto-de-dos-dias", created=_hace(2))
            H._archivar(db)
        self.assertIn("texto-de-dos-dias", self.archivados())

    def test_carta_de_tres_dias_sigue_en_el_buzon(self):
        # Una carta no despierta a nadie: espera Fase 0. Su reloj es una semana.
        with H._db() as db:
            _insertar(db, "carta-fresca", urgency="carta", created=_hace(3))
            H._archivar(db)
        self.assertNotIn("carta-fresca", self.archivados())

    def test_carta_de_diez_dias_se_archiva(self):
        with H._db() as db:
            _insertar(db, "carta-vieja", urgency="carta", created=_hace(10))
            H._archivar(db)
        self.assertIn("carta-vieja", self.archivados())

    def test_la_carta_aguanta_mas_que_el_texto(self):
        # Contraste explicito: la MISMA edad, distinto destino.
        with H._db() as db:
            _insertar(db, "texto-4d", urgency="text", created=_hace(4))
            _insertar(db, "carta-4d", urgency="carta", created=_hace(4))
            H._archivar(db)
        arch = self.archivados()
        self.assertIn("texto-4d", arch)
        self.assertNotIn("carta-4d", arch)

    def test_lo_leido_sale_del_buzon_EN_EL_ACTO(self):
        # Sin plazo y sin mirar la fecha: recien marcado 'done' ya no es buzon.
        with H._db() as db:
            _insertar(db, "done-de-ahora", status="done", created=_hace(0))
            _insertar(db, "done-sin-fecha", status="done", created="fecha rara")
            _insertar(db, "stuck-de-ahora", status="stuck", created=_hace(0))
            H._archivar(db)
        arch = self.archivados()
        self.assertIn("done-de-ahora", arch)
        self.assertIn("done-sin-fecha", arch)
        self.assertIn("stuck-de-ahora", arch)
        self.assertEqual(self.en_el_buzon(), set())

    def test_un_read_en_vuelo_no_se_archiva_nunca(self):
        # El candado contra la cuchilla de los 900s: 'read' es trabajo vivo.
        with H._db() as db:
            _insertar(db, "en-vuelo", status="read", created=_hace(400),
                      claimed_at=1.0)
            H._archivar(db)
        self.assertNotIn("en-vuelo", self.archivados())

    def test_lo_que_no_se_puede_fechar_no_se_esconde(self):
        with H._db() as db:
            _insertar(db, "sin-fecha-ni-sello", created="fecha rara")
            H._archivar(db)
        self.assertNotIn("sin-fecha-ni-sello", self.archivados())

    def test_si_created_no_sirve_la_fecha_sale_del_id(self):
        with H._db() as db:
            _insertar(db, "20260723-185629-671902__vulcanus__to-aurelius__fyi",
                      created="")
            H._archivar(db)
        self.assertIn("20260723-185629-671902__vulcanus__to-aurelius__fyi",
                      self.archivados())

    def test_solo_barre_al_agente_pedido(self):
        with H._db() as db:
            _insertar(db, "de-aurelius", created=_hace(9), to_agent="aurelius")
            _insertar(db, "de-leo", created=_hace(9), to_agent="leo")
            H._archivar(db, "aurelius")
        arch = self.archivados()
        self.assertIn("de-aurelius", arch)
        self.assertNotIn("de-leo", arch)


class TopeDelBuzon(ArchivoBase):
    """«Lo que quiero es acotar cuantas cosas estan en ese buzon peligroso a la
    vez» (Jose 2026-09-22). Los relojes acotan la EDAD; esto acota el VOLUMEN,
    que es lo que de verdad limita el dano: con tope N la peor tormenta son N
    despertares, no ochenta y dos."""

    def test_el_buzon_no_pasa_del_tope(self):
        with H._db() as db:
            for i in range(9):
                _insertar(db, f"m{i}", created=_hace(9 - i))
            H._tope_buzon(db, "aurelius")
        self.assertEqual(len(self.en_el_buzon()), H.ARCHIVO_TOPE_BUZON)

    def test_desaloja_a_los_MAS_VIEJOS_y_nunca_al_recien_llegado(self):
        with H._db() as db:
            _insertar(db, "el-mas-viejo", created=_hace(9))
            for i in range(H.ARCHIVO_TOPE_BUZON):
                _insertar(db, f"medio{i}", created=_hace(5 - i * 0.1))
            _insertar(db, "el-recien-llegado", created=_hace(0))
            H._tope_buzon(db, "aurelius")
        self.assertIn("el-recien-llegado", self.en_el_buzon())
        self.assertIn("el-mas-viejo", self.archivados())

    def test_el_tope_no_toca_lo_que_esta_en_vuelo(self):
        with H._db() as db:
            _insertar(db, "en-vuelo", status="read", created=_hace(9), claimed_at=1.0)
            for i in range(9):
                _insertar(db, f"n{i}", created=_hace(8 - i))
            H._tope_buzon(db, "aurelius")
        self.assertIn("en-vuelo", self.en_el_buzon())

    def test_el_tope_es_por_agente_no_global(self):
        with H._db() as db:
            for i in range(9):
                _insertar(db, f"a{i}", created=_hace(9 - i), to_agent="aurelius")
            _insertar(db, "de-leo", created=_hace(9), to_agent="leo")
            H._tope_buzon(db, "aurelius")
        self.assertIn("de-leo", self.en_el_buzon())

    def test_con_tope_cero_no_hace_nada_pero_se_sabe(self):
        tope = H.ARCHIVO_TOPE_BUZON
        H.ARCHIVO_TOPE_BUZON = 0
        try:
            with H._db() as db:
                for i in range(9):
                    _insertar(db, f"z{i}", created=_hace(9 - i))
                self.assertEqual(H._tope_buzon(db, "aurelius"), [])
            self.assertEqual(len(self.en_el_buzon()), 9)
        finally:
            H.ARCHIVO_TOPE_BUZON = tope


class PuertasHTTP(ArchivoBase):
    """El archivo por HTTP: /inbox no lo enseña, /archivo sí."""

    def setUp(self):
        super().setUp()
        # TOKEN lo crea main() al arrancar el hub; en la suite no hay main().
        self._token = getattr(H, "TOKEN", None)
        H.TOKEN = "token-de-prueba"
        self.srv = H.ThreadingHTTPServer(("127.0.0.1", 0), H.Handler)
        self.port = self.srv.server_address[1]
        self.hilo = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.hilo.start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        if self._token is None:
            del H.TOKEN
        else:
            H.TOKEN = self._token
        super().tearDown()

    def _get(self, ruta):
        req = urllib.request.Request(f"http://127.0.0.1:{self.port}{ruta}",
                                     headers={"X-JELA-Token": H.TOKEN})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read())

    def _post(self, ruta, payload):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{ruta}",
            data=json.dumps(payload).encode(),
            headers={"X-JELA-Token": H.TOKEN, "Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.status, json.loads(r.read())

    def _sembrar(self):
        with H._db() as db:
            _insertar(db, "atraso-de-julio", created=_hace(60),
                      subject="pendiente de julio", body="la wiki patristica")
            _insertar(db, "de-hoy", created=_hace(0), subject="de hoy")

    def test_inbox_unread_no_muestra_el_atraso_viejo(self):
        self._sembrar()
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(code, 200)
        ids = {m["id"] for m in d["messages"]}
        self.assertEqual(ids, {"de-hoy"})

    def test_inbox_con_status_all_tampoco_muestra_el_archivo(self):
        self._sembrar()
        self._get("/inbox?agent=aurelius&status=unread")   # dispara el barrido
        code, d = self._get("/inbox?agent=aurelius&status=all")
        self.assertEqual(code, 200)
        ids = {m["id"] for m in d["messages"]}
        self.assertNotIn("atraso-de-julio", ids)
        self.assertIn("de-hoy", ids)

    def test_pedir_status_archivado_por_inbox_es_400_y_senala_la_puerta(self):
        code, d = self._get("/inbox?agent=aurelius&status=archivado")
        self.assertEqual(code, 400)
        self.assertIn("/archivo", d["error"])

    def test_archivo_lo_devuelve_y_busca_por_texto(self):
        self._sembrar()
        self._get("/inbox?agent=aurelius&status=unread")
        code, d = self._get("/archivo?agent=aurelius")
        self.assertEqual(code, 200)
        self.assertIn("atraso-de-julio", {m["id"] for m in d["messages"]})
        code, d = self._get("/archivo?agent=aurelius&q=patristica")
        self.assertEqual([m["id"] for m in d["messages"]], ["atraso-de-julio"])
        code, d = self._get("/archivo?agent=aurelius&q=algo-que-no-existe")
        self.assertEqual(d["messages"], [])

    def test_check_lo_marca_leido_y_deja_de_poder_despertar_a_nadie(self):
        # Dentro de la GRACIA el mensaje sigue en el buzon — pero ya NO es
        # 'unread', que es lo unico que el poller mira. O sea: no puede volver a
        # despertar a nadie ni un segundo despues de leerse.
        with H._db() as db:
            _insertar(db, "recien-llegado", created=_hace(0), subject="urgente")
        code, d = self._post("/check", {"agent": "aurelius"})
        self.assertEqual(code, 200)
        self.assertEqual([m["id"] for m in d["messages"]], ["recien-llegado"])
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(d["messages"], [])

    def test_dentro_de_la_gracia_el_mensaje_leido_TODAVIA_esta_en_el_buzon(self):
        # Jose pidio «max 1 min o dos para que de tiempo a que actuen». Sin esta
        # prueba, la gracia se podria borrar del codigo y la suite seguiria verde.
        with H._db() as db:
            _insertar(db, "acabo-de-leerlo", created=_hace(0))
        self._post("/check", {"agent": "aurelius"})
        self._get("/inbox?agent=aurelius&status=unread")   # dispara el barrido
        self.assertIn("acabo-de-leerlo", self.en_el_buzon())
        self.assertNotIn("acabo-de-leerlo", self.archivados())

    def test_pasada_la_gracia_lo_leido_se_va_al_archivo(self):
        gracia = H.ARCHIVO_GRACIA_LEIDO
        H.ARCHIVO_GRACIA_LEIDO = 0        # la gracia se cumple al instante
        try:
            with H._db() as db:
                _insertar(db, "ya-leido", created=_hace(0))
            self._post("/check", {"agent": "aurelius"})
            self._get("/inbox?agent=aurelius&status=unread")   # dispara el barrido
            self.assertEqual(self.en_el_buzon(), set())
            self.assertIn("ya-leido", self.archivados())
        finally:
            H.ARCHIVO_GRACIA_LEIDO = gracia

    def test_dentro_de_la_gracia_el_original_sigue_alcanzable_para_responder(self):
        # `reply()` hace peek() del original para heredar la ruta. Sin gracia ni
        # respaldo, archivar rapido romperia TODA respuesta.
        with H._db() as db:
            _insertar(db, "voy-a-responder", created=_hace(0))
        self._post("/check", {"agent": "aurelius"})
        code, d = self._get("/message?id=voy-a-responder")
        self.assertEqual(code, 200)
        self.assertEqual(d["from_agent"], "ignis")

    def test_se_puede_responder_a_un_mensaje_YA_ARCHIVADO(self):
        # El candado de verdad: aunque el original ya se haya mudado, /message lo
        # resuelve contra el archivo. Por eso podemos archivar agresivamente.
        with H._db() as db:
            _insertar(db, "viejisimo", created=_hace(90))
            H._archivar(db)
        self.assertEqual(self.en_el_buzon(), set())
        code, d = self._get("/message?id=viejisimo")
        self.assertEqual(code, 200)
        self.assertEqual(d["desde"], "archivo")
        self.assertEqual(d["from_agent"], "ignis")
        self.assertEqual(d["to_agent"], "aurelius")

    def test_el_adjunto_de_un_mensaje_YA_ARCHIVADO_se_sigue_bajando(self):
        # /check entrega la METADATA del adjunto (su id) y el bajarlo es otra llamada.
        # Pasada la gracia el mensaje y su adjunto se mudan al archivo: si /attachment
        # solo mirara el buzon, el id que el agente tiene en la mano daria 404 — el
        # mismo hueco que /message ya cubre para reply().
        import base64
        with H._db() as db:
            _insertar(db, "con-pdf", created=_hace(90))
            db.execute("INSERT INTO attachments(id,msg_id,name,mime,size,sha256,data) "
                       "VALUES(?,?,?,?,?,?,?)",
                       ("con-pdf__att0", "con-pdf", "x.txt", "text/plain", 4, "abc", b"hola"))
            H._archivar(db)
        self.assertEqual(self.en_el_buzon(), set())
        code, d = self._get("/message?id=con-pdf")
        self.assertEqual((code, [a["id"] for a in d["attachments"]]), (200, ["con-pdf__att0"]))
        code, d = self._get("/attachment?id=con-pdf__att0")
        self.assertEqual(code, 200, d)
        self.assertEqual(base64.b64decode(d["data"]), b"hola")
        self.assertEqual(d["msg_id"], "con-pdf")

    def test_un_adjunto_que_no_existe_sigue_dando_404(self):
        code, d = self._get("/attachment?id=no-existe__att0")
        self.assertEqual(code, 404)

    def test_un_id_que_no_existe_sigue_dando_404(self):
        code, d = self._get("/message?id=no-existe-en-ningun-lado")
        self.assertEqual(code, 404)

    def test_check_devuelve_el_cuerpo_ANTES_de_mudarlo(self):
        # El orden importa: si se archivara antes de leer, /check devolveria vacio.
        with H._db() as db:
            _insertar(db, "con-cuerpo", created=_hace(0), body="el cuerpo entero")
        code, d = self._post("/check", {"agent": "aurelius"})
        self.assertEqual(d["messages"][0]["body"], "el cuerpo entero")

    def test_read_lo_saca_de_unread_y_tras_la_gracia_del_buzon(self):
        gracia = H.ARCHIVO_GRACIA_LEIDO
        H.ARCHIVO_GRACIA_LEIDO = 0
        try:
            with H._db() as db:
                _insertar(db, "leo-este", created=_hace(0))
                _insertar(db, "este-no", created=_hace(0))
            code, d = self._post("/read", {"id": "leo-este"})
            self.assertEqual(code, 200)
            self._get("/inbox?agent=aurelius&status=unread")
            self.assertEqual(self.en_el_buzon(), {"este-no"})
            self.assertIn("leo-este", self.archivados())
        finally:
            H.ARCHIVO_GRACIA_LEIDO = gracia

    def test_archivar_forzado_barre_y_dice_cuantos(self):
        self._sembrar()
        code, d = self._post("/archivar", {"agent": "aurelius"})
        self.assertEqual(code, 200)
        self.assertEqual(d["archivados"], 1)
        self.assertEqual(d["ids"], ["atraso-de-julio"])


if __name__ == "__main__":
    unittest.main()
