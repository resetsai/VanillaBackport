#!/usr/bin/env bash
# Run from the root of the build branch on a disposable Linux runner.
set -euo pipefail

src="$GITHUB_WORKSPACE"
mkdir -p "$src/dist" "$src/libs"
platform_sha=61d9016b67bc4f920e55faf459d550aba3420357
git clone --branch build/neoforge-1.21.1 --no-tags --depth=1 https://github.com/resetsai/Platform.git "$RUNNER_TEMP/platform"
platform="$RUNNER_TEMP/platform"
test "$(git -C "$platform" rev-parse HEAD)" = "$platform_sha" || {
  git -C "$platform" fetch --depth=1 origin "$platform_sha"
  git -C "$platform" checkout --detach "$platform_sha"
}
export PLATFORM_DIR="$platform"

# Resolve the main build's developer-local libraries from the source build.
python3 - <<'PY'
from pathlib import Path
import os, re
for root in (Path(os.environ['PLATFORM_DIR']), Path('.')):
    def replace(name, old, new):
        path = root / name
        text = path.read_text()
        assert old in text, (name, old)
        path.write_text(text.replace(old, new))
    replace('settings.gradle', "include 'fabric'", '')
    replace('gradle.properties', 'enabled_platforms = fabric,neoforge', 'enabled_platforms = neoforge')
    replace('settings.gradle', 'https://files.minecraftforge.net/maven/', 'https://maven.minecraftforge.net/')
    replace('build.gradle', 'https://maven.parchmentmc.org', 'https://maven.neoforged.net/releases/')
    replace('build.gradle', 'flatDir { dirs "/libs" }', '')
    # Limit special-purpose repositories to their own modules.
    gradle = root / 'build.gradle'
    text = gradle.read_text()
    for url, group in [('https://cursemaven.com','curse.maven'), ('https://api.modrinth.com/maven','maven.modrinth')]:
        text = text.replace('maven { url "' + url + '" }', 'exclusiveContent { forRepository { maven { url "' + url + '" } }; filter { includeGroup "' + group + '" } }')
    text = re.sub(r'^ *maven \{ url "https://(?:jitpack.io|maven.gegy.dev|maven.bawnorton.com/releases)" \}\s*$', '', text, flags=re.M)
    gradle.write_text(text)
replace('common/build.gradle', 'modImplementation "flatDir:Platform-common-1.21.1-$rootProject.platform_indev_version"', "implementation files(rootProject.file('libs/platform-named.jar'))")
replace('neoforge/build.gradle', 'modImplementation "flatDir:Platform-neoforge-1.21.1:$rootProject.platform_indev_version"', "modImplementation files(rootProject.file('libs/platform-neoforge.jar'))")
PY

# Platform's public 1.21.1 tree predates the move of this class in VB 1.2.2.
# Use the last upstream implementation before the move, changing only the package.
old=898c627bd39952de72f1834714323c878f2052ee
model_path=common/src/main/java/com/blackgear/vanillabackport/client/level/renderer/item/ModelBoundingBoxManager.java
model_dir="$platform/common/src/main/java/com/blackgear/platform/client/v2/render"
curl -fsSL --retry 4 "https://raw.githubusercontent.com/resetsai/VanillaBackport/$old/$model_path" -o "$RUNNER_TEMP/model.java"
test "$(git hash-object "$RUNNER_TEMP/model.java")" = f39868f64e9d68fa9a9c953dc15cee248a8d73f8
mkdir -p "$model_dir"
sed 's/^package com.blackgear.vanillabackport.client.level.renderer.item;/package com.blackgear.platform.client.v2.render;/' "$RUNNER_TEMP/model.java" > "$model_dir/ModelBoundingBoxManager.java"
sed -i 's/^mod_version = 1.4.0.2640.1$/mod_version = 1.4.0.2640.1-vb.1/' "$platform/gradle.properties"

gradle_args=(--console=plain --no-daemon --no-parallel --max-workers=3 "-Dorg.gradle.jvmargs=-Xmx5g -Dfile.encoding=UTF-8")
echo "::group::Build Platform $platform_sha"
(
 cd "$platform"
 bash gradlew "${gradle_args[@]}" :common:jar :neoforge:build
 find common/build neoforge/build -name '*.jar'
)
echo "::endgroup::"
cp "$platform"/common/build/devlibs/Platform-common-*-dev.jar libs/platform-named.jar
cp "$platform"/neoforge/build/libs/Platform-neoforge-1.21.1-1.4.0.2640.1-vb.1.jar libs/platform-neoforge.jar
cp "$platform"/neoforge/build/libs/Platform-neoforge-1.21.1-1.4.0.2640.1-vb.1.jar dist/
echo "::group::Build VanillaBackport"
bash gradlew "${gradle_args[@]}" :neoforge:build
echo "::endgroup::"
cp neoforge/build/libs/VanillaBackport-neoforge-1.21.1-1.2.2.jar dist/
python3 - <<'PY'
import tomllib, zipfile, json
from pathlib import Path
expected={'vanillabackport','platform'}
for path in sorted(Path('dist').glob('*.jar')):
    with zipfile.ZipFile(path) as jar:
        assert jar.testzip() is None
        meta=tomllib.loads(jar.read('META-INF/neoforge.mods.toml').decode())
        mod,=meta['mods']
        expected.remove(mod['modId'])
        assert mod['version'] in ('1.2.2','1.4.0.2640.1-vb.1')
        for mixin in meta['mixins']:
            json.loads(jar.read(mixin['config']))
        print(path,mod['modId'],mod['version'],len(jar.namelist()))
        if mod['modId']=='platform':
            assert 'com/blackgear/platform/client/v2/render/ModelBoundingBoxManager.class' in jar.namelist()
assert not expected
PY
(cd dist && sha256sum -- *.jar | tee SHA256SUMS && zip -0 -q "$RUNNER_TEMP/runtime.zip" *.jar SHA256SUMS)
# Only an encrypted, short-lived artifact is uploaded. No public binary releases.
openssl cms -encrypt -binary -aes-256-cbc -in "$RUNNER_TEMP/runtime.zip" -outform DER -out "$src/runtime.cms" .github/ci/recipient.pem
