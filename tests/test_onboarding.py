import shutil
import subprocess
from pathlib import Path

import pytest
from bs4 import BeautifulSoup
from fastapi.testclient import TestClient

from app.config import Settings
from app.connectors.dsba import DsbaCatalog
from app.main import create_app


def test_login_collects_dsba_selection_without_manual_connection_form():
    guest = Settings(_env_file=None, demo_mode=False, fake_data_enabled=False)
    with TestClient(create_app(guest)) as api:
        html = BeautifulSoup(api.get("/").text, "html.parser")
        assert html.body["data-demo-mode"] == "false"
        login = html.select_one("#signup-form")
        assert login.select_one('input[name="name"]')
        assert html.body["data-fake-enabled"] == "false"
        # Кнопка примера видна, только когда сервер разрешил учебные данные.
        assert not login.select_one("#signup-demo")
        assert login.select_one("#signup-own")
        for name in ("program", "year", "group", "sub"):
            assert login.select_one(f'select[name="{name}"]'), name
        assert login.select_one("#signup-subject-options")
        assert login.select_one("#signup-retry")
        assert html.select_one("#edit-profile-button")
        assert not html.select_one("#dsba-form")
        assert not html.select_one("#dsba-connection")
    with TestClient(create_app(Settings(_env_file=None, demo_mode=True))) as api:
        assert 'data-demo-mode="true"' in api.get("/").text
    with TestClient(create_app(Settings(_env_file=None, fake_data_enabled=True))) as api:
        html = BeautifulSoup(api.get("/").text, "html.parser")
        assert html.select_one("#signup-form #signup-demo")


def test_fake_data_is_unavailable_when_disabled():
    with TestClient(create_app(Settings(_env_file=None, fake_data_enabled=False))) as api:
        response = api.get("/api/v1/dashboard?data_source=fake")
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "fake_data_disabled"
        assert api.get("/demo/materials/anything").status_code == 404


@pytest.mark.skipif(shutil.which("node") is None, reason="Node.js нужен для JS-проверок в CI")
def test_profile_migration_and_catalog_boundaries():
    catalog = DsbaCatalog.model_validate(
        {
            "academic_year": "2026/2027",
            "programs": [
                {
                    "id": "dsba",
                    "name": "DSBA",
                    "title": "DSBA",
                    "years": [
                        {
                            "year": 1,
                            "label": "1 курс",
                            "groups": ["261", "262"],
                            "subgroups": ["1", "2"],
                            "subjects": ["cpp", "calculus"],
                            "names": {"cpp": "C++", "calculus": "Calculus"},
                        },
                        {
                            "year": 2,
                            "label": "2 курс",
                            "groups": [],
                            "subgroups": [],
                            "subjects": [],
                            "names": {},
                        },
                    ],
                }
            ],
        }
    )
    script = """
      import fs from 'node:fs';
      import assert from 'node:assert/strict';
      const code = fs.readFileSync(process.argv[1], 'utf8');
      const {normalizeName, completeProfile, initials, savedSelection,
        selectionFromCatalog, selectedDataSource} = await import(
        'data:text/javascript;base64,' + Buffer.from(code).toString('base64')
      );
      const catalog = JSON.parse(fs.readFileSync(0, 'utf8'));
      const selection = {program:'dsba', year:1, group:'261', sub:'', subjects:[]};
      const old = {name:'Тестовый Студент', group:'261'};
      const choice = {source_id:'dsba:' + 'a'.repeat(32), selection};
      assert.equal(selectedDataSource(null, null, true), 'fake');
      assert.equal(completeProfile({name:old.name, data_source:'fake'}, null, true), true);
      // Имя не обязательно: группы или явного выбора достаточно.
      assert.equal(completeProfile({name:'', data_source:'fake'}, null, true), true);
      assert.equal(completeProfile({name:'', data_source:'own'}, null), true);
      assert.equal(selectedDataSource({data_source:'own'}, null, true), 'own');
      // Disabled fake data: old fake profiles must pick a real group again.
      assert.equal(selectedDataSource(null, null), 'live');
      assert.equal(completeProfile({name:old.name, data_source:'fake'}, null), false);
      assert.equal(selectedDataSource({name:old.name, data_source:'fake'}, null), 'live');
      assert.equal(selectedDataSource(old, choice), 'live');
      const fakeWithSavedDsba = {name:old.name, data_source:'fake', dsba:choice};
      assert.equal(selectedDataSource(fakeWithSavedDsba, choice, true), 'fake');
      assert.equal(selectedDataSource(fakeWithSavedDsba, choice), 'live');
      assert.deepEqual(savedSelection(fakeWithSavedDsba, null), choice);
      assert.equal(completeProfile(old, null), false); // legacy name/group need DSBA choices
      assert.equal(completeProfile(old, savedSelection(old, choice)), true);
      assert.equal(normalizeName(null), '');
      assert.equal(normalizeName(' Тестовый   Студент '), old.name);
      const current = {name:old.name, dsba:choice};
      const legacy = {...choice, source_id:'dsba:'+'b'.repeat(32)};
      assert.deepEqual(savedSelection(current, legacy), choice);
      assert.equal(savedSelection({...current, dsba:{}}, choice), null);
      assert.equal(completeProfile({name:'Однослово'}, choice), true);
      assert.equal(completeProfile(null, null, true), false);
      assert.equal(initials('Иванова Анна Петровна') + initials('аня') + initials(''), 'ИАА');
      assert.deepEqual(selectionFromCatalog(catalog, {...selection, year:'1'}), selection);
      assert.equal(selectionFromCatalog(catalog, {...selection, group:'invented'}), null);
      assert.equal(selectionFromCatalog(catalog, {...selection, sub:'9'}), null);
      assert.equal(selectionFromCatalog(catalog, {...selection, subjects:['unknown']}), null);
      const custom = selectionFromCatalog(catalog, {...selection, subjects:['cpp','cpp']});
      assert.deepEqual(custom, {...selection, subjects:['cpp']});
      const general = {...selection, year:2, group:''};
      assert.deepEqual(selectionFromCatalog(catalog, general), general);
      assert.equal(selectionFromCatalog(catalog, {...general, group:'261'}), null);
    """
    module = Path(__file__).resolve().parents[1] / "frontend/static/js/dsba-profile.js"
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, str(module)],
        input=catalog.model_dump_json(),
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode == 0, result.stdout + result.stderr
