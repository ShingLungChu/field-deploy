"""v0.7 UI-support contracts. Temporary stores, no SSH or customer data."""
import json
import pytest
from field_deploy.api import create_app
from field_deploy.models import Project, Server, Module, Application
from field_deploy.store import Store


@pytest.fixture
def sandbox(tmp_path):
    app = create_app(tmp_path / 'ui-support', 'sandbox-session')
    store = app.state.store
    store.unlock('sandbox-master-passphrase')
    store.save_project(Project(id='site', name='沙盒', servers=[Server(id='srv', host='192.0.2.10', username='deploy', password='sandbox-password', host_key='SHA256:'+'a'*43)], applications=[Application(id='ptms', module_id='ptms', name='支付', server_id='srv', directory='/data/ptms')]))
    def route(path, method='PUT'):
        return next(r.endpoint for r in app.routes if getattr(r, 'path', '') == '/api/projects/{project_id}/'+path and method in r.methods)
    route.app = app
    return store, route


def test_t2_server_save_preserves_latest_application_and_secret(sandbox):
    store, route = sandbox
    stale = Server.model_validate(store.project('site')['servers'][0])
    latest = store.project('site'); latest['applications'][0]['version'] = 'changed-while-open'
    store.save_project(Project.model_validate(latest))
    stale.alias = 'UAT'
    result = route('servers/{server_id}')('site', 'srv', stale)
    assert result['applications'][0]['version'] == 'changed-while-open'
    assert result['servers'][0]['password'] == ''
    assert store.project('site', True)['servers'][0]['password'] == 'sandbox-password'


@pytest.mark.parametrize('fingerprint', ['', 'SHA256:'+'b'*43])
def test_t2_registered_fingerprint_cannot_change(sandbox, fingerprint):
    store, route = sandbox
    server = Server.model_validate(store.project('site')['servers'][0]); server.host_key = fingerprint
    with pytest.raises(ValueError, match='已登记指纹'):
        route('servers/{server_id}')('site', 'srv', server)
    assert store.project('site')['servers'][0]['host_key'] == 'SHA256:'+'a'*43


def test_t2_new_server_requires_credentials(sandbox):
    _, route = sandbox
    with pytest.raises(ValueError, match='登录密码'):
        route('servers/{server_id}')('site', 'new', Server(id='new', host='192.0.2.11', username='deploy'))


def test_t6_merge_is_idempotent_and_conflicts_preserve_existing(sandbox):
    store, route = sandbox
    init = route('modules/initialize', 'POST')
    body = [Module(id='ptms', name='wrong'), Module(id='ctms', name='调度'), Module(id='ctms', name='调度'), Module(id='conflict', name='one'), Module(id='conflict', name='two')]
    result = init('site', body)
    assert result == {'added': ['ctms'], 'skipped': [], 'conflicts': ['ptms', 'conflict']}
    assert init('site', [Module(id='ctms', name='调度')]) == {'added': [], 'skipped': ['ctms'], 'conflicts': []}
    assert {m['id']: m['name'] for m in store.project('site')['module_dictionary']} == {'ptms': '支付', 'ctms': '调度'}


def disable(store):
    data=store.project('site'); data['module_dictionary'][0]['enabled']=False
    store.save_project(Project.model_validate(data))


def test_t6_merge_does_not_reenable_disabled_entry(sandbox):
    store, route = sandbox; disable(store)
    assert route('modules/initialize', 'POST')('site', [Module(id='ptms', name='支付')])['skipped'] == ['ptms']
    assert store.project('site')['module_dictionary'][0]['enabled'] is False


def test_t3_disabled_entry_existing_application_and_log_profile_remain_editable(sandbox):
    store, _ = sandbox; disable(store)
    data=store.project('site'); data['applications'][0]['version']='new-version'
    data['applications'].append({**data['applications'][0], 'id':'audit', 'source_app_id':'ptms', 'log_path':'/data/ptms/logs/audit.log'})
    store.save_project(Project.model_validate(data))
    assert len(store.project('site')['applications']) == 2


def test_t3_disabled_entry_rejects_new_deployment(sandbox):
    store, _ = sandbox; disable(store)
    data=store.project('site'); data['applications'].append({**data['applications'][0], 'id':'new', 'directory':'/data/other'})
    with pytest.raises(ValueError, match='已停用'):
        store.save_project(Project.model_validate(data))
    assert len(store.project('site')['applications']) == 1


def test_t6_dictionary_edit_merges_and_detects_stale_name(sandbox):
    store, route = sandbox; save = route('modules/{module_id}')
    mutation = save.__annotations__['body']
    save('site', 'ptms', mutation(entry=Module(id='ptms', name='支付结算'), original_name='支付'))
    assert store.project('site')['applications'][0]['name'] == '支付结算'
    with pytest.raises(ValueError, match='已被修改'):
        save('site', 'ptms', mutation(entry=Module(id='ptms', name='stale'), original_name='支付'))
    with pytest.raises(ValueError, match='已存在'):
        save('site', 'ptms', mutation(entry=Module(id='ptms', name='new')))


def test_t6_referenced_dictionary_cannot_be_deleted(sandbox):
    store, route = sandbox
    with pytest.raises(ValueError, match='不能删除'):
        route('modules/{module_id}', 'DELETE')('site', 'ptms')
    assert store.project('site')['module_dictionary']


def test_t6_legacy_and_offline_transfer_compatibility(sandbox, tmp_path):
    store, _ = sandbox
    assert Module(id='legacy', name='旧字典').enabled is True
    disable(store)
    transferred=Store(tmp_path / 'transferred'); transferred.unlock('sandbox-master-passphrase')
    transferred.save_project(Project.model_validate(store.project('site', True)))
    assert transferred.project('site')['module_dictionary'][0]['enabled'] is False
    assert transferred.project('site', True)['servers'][0]['password'] == 'sandbox-password'


def test_t6_workbook_roundtrip_preserves_disabled_and_legacy_defaults(sandbox):
    import io
    from openpyxl import load_workbook
    from field_deploy.excel import export_workbook, import_workbook
    store, _ = sandbox; disable(store)
    project = Project.model_validate(store.project('site'))
    raw = export_workbook(project)
    restored, _ = import_workbook(raw, 'site', '沙盒')
    assert restored.module_dictionary[0].enabled is False
    workbook = load_workbook(io.BytesIO(raw)); workbook['应用字典'].delete_cols(3)
    old = io.BytesIO(); workbook.save(old)
    legacy, _ = import_workbook(old.getvalue(), 'site', '沙盒')
    assert legacy.module_dictionary[0].enabled is True


def test_t2_and_t6_edits_preserve_list_order(sandbox):
    store, route = sandbox
    data=store.project('site'); data['servers'].append(Server(id='other', host='192.0.2.20', username='deploy', password='sandbox').model_dump())
    data['module_dictionary'].append(Module(id='other', name='其他').model_dump())
    store.save_project(Project.model_validate(data))
    server=Server.model_validate(store.project('site')['servers'][0]); server.alias='编辑别名'
    route('servers/{server_id}')('site','srv',server)
    save=route('modules/{module_id}'); mutation=save.__annotations__['body']
    save('site','ptms',mutation(entry=Module(id='ptms',name='新名称'),original_name='支付'))
    saved=store.project('site')
    assert [s['id'] for s in saved['servers']] == ['srv','other']
    assert [m['id'] for m in saved['module_dictionary']] == ['ptms','other']


def test_t2_and_t6_http_contracts(sandbox):
    from fastapi.testclient import TestClient
    store, route = sandbox
    headers = {'Authorization': 'Bearer sandbox-session'}
    with TestClient(route.app) as client:
        response=client.post('/api/projects/site/modules/initialize',headers=headers,json=[{'id':'ctms','name':'调度'}])
        assert response.status_code == 200
        assert response.json()['added'] == ['ctms']
        response=client.put('/api/projects/site/modules/ctms',headers=headers,json={'entry':{'id':'ctms','name':'调度','enabled':False},'original_name':'调度'})
        assert response.status_code == 200
        assert next(m for m in response.json()['module_dictionary'] if m['id']=='ctms')['enabled'] is False
        body=store.project('site')['servers'][0]; body['alias']='HTTP 保存'
        response=client.put('/api/projects/site/servers/srv',headers=headers,json=body)
        assert response.status_code == 200
        assert response.json()['servers'][0]['alias'] == 'HTTP 保存'
        assert 'sandbox-password' not in response.text
