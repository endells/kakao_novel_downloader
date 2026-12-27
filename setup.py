from plugin import create_plugin_instance

P = create_plugin_instance({
    'filepath': __file__, 'use_db': True, 'use_default_setting': True,
    'home_module': 'basic', 'setting_menu': None, 'default_route': 'normal',
    'menu': {'uri': __package__, 'name': '카카오소설 다운로더', 'list': [
        {'uri': 'basic/works', 'name': '이미지 저장'},
        {'uri': 'basic/mobile', 'name': '이미지 보관함'},
        {'uri': 'basic/legacy', 'name': '기존 방식'},
        {'uri': 'basic/setting', 'name': '설정'},
        {'uri': 'basic/logs', 'name': '실행 로그'},
    ]},
})

from .mod_basic import ModuleBasic
P.set_module_list([ModuleBasic])
