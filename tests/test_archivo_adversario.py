"""Lo que la revision adversaria del ARCHIVO rompio el 2026-09-22, convertido en ley.

Cuatro fallos medidos contra 2.12.0 (a06de1b) con la suite de 31 en verde:

  1. LEER DEPENDIA DE ESCRIBIR. Con el archivo inabrible, /inbox moria
     (RemoteDisconnected: buzon a oscuras) y /check marcaba 'done', hacia commit y
     moria antes de entregar el cuerpo. Correo PERDIDO.
  2. SIN CLAVE. `CREATE TABLE AS SELECT` no copia la PRIMARY KEY: `INSERT OR
     REPLACE` insertaba otra fila y el corte entre copiar y borrar dejaba DOS
     copias en el archivo. «La proxima pasada lo limpia» era falso.
  3. EN SILENCIO. El aviso del tope era un print a stdout, que en la finca acaba
     en hub.out y nadie lee. «Nada desaparece en silencio» era falso.
  4. DERIVA EN ATTACHMENTS. Solo `messages` seguia las migraciones del buzon; una
     columna nueva en `attachments` rompia todo archivado con adjuntos.

Y el candado que pidio Jose: /health publica el sha256 de las fuentes del hub
para que el repo y el hub vivo no puedan divergir sin un rojo.

Falsabilidad (comprobada al escribir la suite): quita `_sin_romper_la_lectura`
de /check y `test_check_entrega_el_cuerpo_aunque_el_archivo_no_abra` se pone
rojo; quita el `CREATE UNIQUE INDEX` y `test_la_recopia_no_duplica` cae; quita
el `INSERT INTO arch.desalojos` y los dos tests de desalojos caen.
"""
import hashlib
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).parents[1]
sys.path.insert(0, str(ROOT / "hub"))
sys.path.insert(0, str(ROOT / "tests"))

import jela_mail_config as C  # noqa: E402
import jela_mail_hub as H  # noqa: E402
from test_archivo import ArchivoBase, PuertasHTTP, _hace, _insertar  # noqa: E402


class LeerNoDependeDeEscribir(PuertasHTTP):
    """El archivo no abre. Cada ruta principal tiene que salir igual."""

    def _romper_archivo(self):
        # Un directorio que no existe: ATTACH falla con "unable to open database".
        self._arch_sano = C.ARCHIVO_DB
        C.ARCHIVO_DB = str(Path(self._tmp.name) / "no" / "existe" / "arch.db")

    def _sanar_archivo(self):
        C.ARCHIVO_DB = self._arch_sano

    def test_inbox_sobrevive_con_el_archivo_inabrible(self):
        self._romper_archivo()
        with H._db() as db:
            _insertar(db, "viejo", created=_hace(5))
            _insertar(db, "fresco", created=_hace(0))
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(code, 200)
        self.assertIn("fresco", {m["id"] for m in d["messages"]})
        self.assertIn("archivo_error", d)
        # y el viejo NO se perdio: sigue en el buzon esperando la proxima pasada
        self.assertIn("viejo", self.en_el_buzon())

    def test_check_entrega_el_cuerpo_aunque_el_archivo_no_abra(self):
        # El caso que perdia correo: hay algo que archivar (un 'done' legado sin
        # done_at) y el archivo no abre. El cuerpo del nuevo TIENE que llegar.
        self._romper_archivo()
        with H._db() as db:
            _insertar(db, "legado", status="done")
            _insertar(db, "nuevo", created=_hace(0), body="EL CUERPO QUE DEBE LLEGAR")
        code, d = self._post("/check", {"agent": "aurelius"})
        self.assertEqual(code, 200)
        self.assertEqual([m["body"] for m in d["messages"]], ["EL CUERPO QUE DEBE LLEGAR"])
        self.assertEqual(self.en_el_buzon(), {"legado", "nuevo"})

    def test_read_y_send_sobreviven_con_el_archivo_inabrible(self):
        self._romper_archivo()
        with H._db() as db:
            for i in range(H.ARCHIVO_TOPE_BUZON + 1):
                _insertar(db, f"m{i}", created=_hace(1 - i * 0.01))
        # /send dispara el tope, que necesita el archivo: el correo entra igual
        code, d = self._post("/send", {"from": "ignis", "to": "aurelius", "type": "fyi",
                                       "subject": "s", "body": "b", "sig": "x"})
        self.assertEqual(code, 200)
        self.assertIn(d["id"], self.en_el_buzon())
        code, d = self._post("/read", {"id": "m0"})
        self.assertEqual(code, 200)
        self.assertEqual(d["status"], "done")

    def test_cuando_el_archivo_vuelve_la_siguiente_pasada_archiva(self):
        self._romper_archivo()
        with H._db() as db:
            _insertar(db, "viejo", created=_hace(5))
        self._get("/inbox?agent=aurelius&status=unread")
        self.assertIn("viejo", self.en_el_buzon())
        self._sanar_archivo()
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(code, 200)
        self.assertNotIn("archivo_error", d)
        self.assertNotIn("viejo", self.en_el_buzon())
        self.assertIn("viejo", self.archivados())

    def test_health_sobrevive_sin_archivo_y_lo_dice(self):
        self._romper_archivo()
        code, d = self._get("/health")
        self.assertEqual(code, 200)
        self.assertIsNone(d["desalojados_7d"])
        self.assertIn("archivo_error", d)


class ElArchivoTieneClave(ArchivoBase):
    def _indices(self, tabla):
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            return {r[1]: bool(r[2]) for r in con.execute(f"PRAGMA index_list({tabla})")}
        finally:
            con.close()

    def test_messages_y_attachments_tienen_indice_unico_por_id(self):
        with H._db() as db:
            _insertar(db, "x", created=_hace(5))
            H._archivar(db)
        self.assertTrue(self._indices("messages").get("ux_messages_id"))
        self.assertTrue(self._indices("attachments").get("ux_attachments_id"))

    def test_la_recopia_no_duplica(self):
        # Simula el corte entre copiar y borrar: la fila sigue en el buzon y ya
        # esta en el archivo. La siguiente pasada tiene que dejar UNA copia.
        with H._db() as db:
            _insertar(db, "dup", created=_hace(5))
            H._archivar(db)
            _insertar(db, "dup", created=_hace(5))
            H._archivar(db)
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM messages WHERE id='dup'")
                             .fetchone()[0], 1)
        finally:
            con.close()

    def test_un_archivo_legado_con_duplicados_se_sanea(self):
        # Un archivo creado por 2.12.0 (sin clave) y con duplicados dentro: al
        # primer contacto se deduplica y gana el indice.
        with H._db() as db:
            db.execute("ATTACH DATABASE ? AS arch", (C.ARCHIVO_DB,))
            db.execute("CREATE TABLE arch.messages AS SELECT * FROM main.messages WHERE 0")
            db.execute("CREATE TABLE arch.attachments AS SELECT * FROM main.attachments WHERE 0")
            for _ in range(3):
                db.execute("INSERT INTO arch.messages(id,from_agent,to_agent,created,status) "
                           "VALUES('legado','ignis','aurelius',?, 'unread')", (_hace(30),))
            db.commit()
            db.execute("DETACH DATABASE arch")
            _insertar(db, "otro", created=_hace(5))
            H._archivar(db)
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM messages WHERE id='legado'")
                             .fetchone()[0], 1)
        finally:
            con.close()
        self.assertTrue(self._indices("messages").get("ux_messages_id"))


class DerivaDeEsquema(ArchivoBase):
    def test_columna_nueva_en_attachments_no_rompe_el_archivo(self):
        with H._db() as db:
            _insertar(db, "a1", created=_hace(5))
            H._archivar(db)                      # el archivo ya existe
            db.execute("ALTER TABLE attachments ADD COLUMN nueva_att TEXT")
            _insertar(db, "a2", created=_hace(5))
            db.execute("INSERT INTO attachments(id,msg_id,name,mime,size,sha256,data,nueva_att) "
                       "VALUES('att','a2','x','text/plain',1,'h',X'00','v')")
            db.commit()
            H._archivar(db)
        self.assertIn("a2", self.archivados())
        con = sqlite3.connect(C.ARCHIVO_DB)
        try:
            self.assertEqual(con.execute("SELECT nueva_att FROM attachments WHERE id='att'")
                             .fetchone()[0], "v")
        finally:
            con.close()


class NadaDesapareceEnSilencio(PuertasHTTP):
    def test_los_desalojos_del_tope_se_ven_en_health_y_en_inbox(self):
        with H._db() as db:
            for i in range(H.ARCHIVO_TOPE_BUZON + 3):
                _insertar(db, f"m{i}", created=_hace(1 - i * 0.01))
            H._tope_buzon(db, "aurelius")
        code, d = self._get("/health")
        self.assertEqual(code, 200)
        self.assertEqual(d["desalojados_7d"], {"aurelius": 3})
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(d["desalojados_sin_leer_7d"], 3)
        code, d = self._get("/inbox?agent=leo&status=unread")
        self.assertEqual(d["desalojados_sin_leer_7d"], 0)

    def test_lo_archivado_por_reloj_no_cuenta_como_desalojo(self):
        # El reloj archiva lo que ya paso; el tope desaloja lo que no se leyo.
        # Solo lo segundo es perdida, y solo eso se apunta.
        with H._db() as db:
            _insertar(db, "viejo", created=_hace(5))
            H._archivar(db)
        code, d = self._get("/health")
        self.assertEqual(d["desalojados_7d"], {})


class PrimerContactoConElArchivo(PuertasHTTP):
    """El archivo aun no existe. La PRIMERA llamada de cada puerta tiene que salir
    limpia: al escribir esta suite, el saneo de duplicados dejaba una transaccion
    abierta y el DETACH fallaba con «database arch is locked», y el envoltorio
    protector se lo tragaba como archivo_error. Un sensor que calla no es un sensor."""

    def test_el_primer_inbox_no_reporta_archivo_error(self):
        with H._db() as db:
            _insertar(db, "fresco", created=_hace(0))
        code, d = self._get("/inbox?agent=aurelius&status=unread")
        self.assertEqual(code, 200)
        self.assertNotIn("archivo_error", d)
        self.assertEqual(d["desalojados_sin_leer_7d"], 0)

    def test_el_primer_health_y_el_primer_archivo_salen_limpios(self):
        code, d = self._get("/health")
        self.assertEqual(code, 200)
        self.assertNotIn("archivo_error", d)
        self.assertEqual(d["desalojados_7d"], {})
        code, d = self._get("/archivo?agent=aurelius")
        self.assertEqual(code, 200)
        self.assertEqual(d["archivados_total"], 0)
        code, d = self._get("/message?id=no-existe")
        self.assertEqual(code, 404)


class CandadoDeDeriva(PuertasHTTP):
    def test_health_publica_el_sha256_de_sus_fuentes(self):
        code, d = self._get("/health")
        self.assertEqual(code, 200)
        hub = Path(H.__file__)
        esperado = hashlib.sha256(hub.read_bytes()).hexdigest()
        self.assertEqual(d["fuentes"][hub.name], esperado)
        for nombre in ("jela_mail_client.py", "jela_mail_config.py", "jela_mail_sign.py"):
            self.assertIn(nombre, d["fuentes"])
        self.assertEqual(d["version"], H.VERSION)


if __name__ == "__main__":
    unittest.main()
