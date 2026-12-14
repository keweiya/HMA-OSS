"""Compatibility adapter for already-published code/AIDL namespaces.

No icon generation, whole-tree rewriting, or Gradle formatting assumptions.
Retained until minimal-mode device migration is verified.
"""
from pathlib import Path
import shutil
from apply_branding import properties

class Branding:
    def __init__(self, values):
        self.app_id = values['appId']
        self.codename = values['codename']
        self.update_api = values['updateCheckApi']
    @property
    def app_id_path(self):
        return self.app_id.replace('.', '/')
    def replacements(self):
        return [
            ('org.frknkrc44.hma_oss', self.app_id),
            ('org/frknkrc44/hma_oss', self.app_id_path),
            ('icu.nullptr.hidemyapplist', self.app_id + '.legacy'),
            ('icu/nullptr/hidemyapplist', self.app_id_path + '/legacy'),
            ('hide_my_applist_', self.codename + '_state_'),
            ('hide_my_applist', self.codename + '_state'),
            ('hmaoss.sh', self.codename + '.sh'),
            ('hma_oss_zygisk', self.codename),
            ('https://api.github.com/repos/frknkrc44/HMA-OSS/releases/latest', self.update_api),
        ]

def load_branding(root):
    return Branding(properties(Path(root)/'branding.properties'))

def move_package_dirs(root, branding, dry_run):
    for base in ('app/src/main/java','common/src/main/java','common/src/main/aidl','stub/src/main/java','zygote/src/main/java'):
        for old,new in [('org/frknkrc44/hma_oss',branding.app_id_path),('icu/nullptr/hidemyapplist',branding.app_id_path+'/legacy')]:
            source = root/base/old
            if not source.is_dir():
                continue
            target = root/base/new
            if target.exists():
                raise RuntimeError(f'Package destination already exists: {target}')
            target.parent.mkdir(parents=True,exist_ok=True)
            shutil.move(str(source),str(target))

def rename_assets(root, branding, dry_run):
    old = root/'zygote/src/main/assets/hmaoss.sh'
    if not old.exists():
        raise RuntimeError('Expected upstream boot script missing')
    old.rename(old.with_name(branding.codename+'.sh'))
