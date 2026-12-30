"""Reviewed Markdown sets. The version, relative paths and combined SHA-256 travel with Luchtar."""
from pathlib import Path
from typing import NamedTuple


class Guide(NamedTuple):
    repo: str
    revision: str
    folder: str
    purpose: str
    digest: str
    references: str = ""

    @property
    def name(self):
        return self.folder.rsplit("/", 1)[-1]

    @property
    def target(self):
        return Path.home() / ".agents/skills" / self.name


def collection(repo, revision, *rows):
    return tuple(Guide(repo, revision, *row) for row in rows)


GUIDES = {
    "ADB": collection(
        "android/skills", "c3391a1fd07434c7d4e4b34838cbca26e5f569d0",
        ("jetpack-compose/adaptive", "Interfaces adaptables",
            "213f386c35a763182a850a4d4dce8651d73c6e61606817e0d24a17aead6405b6",
            "references/android/develop/ui/compose/layouts/adaptive/flexbox/container-behavior.md "
            "references/android/develop/ui/compose/layouts/adaptive/flexbox/get-started.md "
            "references/android/develop/ui/compose/layouts/adaptive/flexbox/index.md "
            "references/android/develop/ui/compose/layouts/adaptive/flexbox/item-behavior.md "
            "references/android/develop/ui/compose/layouts/adaptive/grid/container-properties.md "
            "references/android/develop/ui/compose/layouts/adaptive/grid/get-started.md "
            "references/android/develop/ui/compose/layouts/adaptive/grid/index.md "
            "references/android/develop/ui/compose/layouts/adaptive/grid/item-properties.md "
            "references/android/develop/ui/compose/layouts/adaptive/mediaquery/index.md "
            "references/android/guide/navigation/navigation-3/recipes/material-listdetail.md "
            "references/android/guide/navigation/navigation-3/save-state.md "
            "references/android/studio/preview/compose-screenshot-testing-with-testsuites.md "
            "references/custom_cursors.md references/foldable-tabletop.md references/keyboard_shortcuts.md "
            "references/letterboxing.md references/tooltips.md"),
        ("build-system/agp/agp-9-upgrade", "Migrar a AGP 9",
            "890bc5ba82cc351eb4660b4cd8ee826c8d6a086e3e1e65f50b7756ee9cd3336c",
            "references/android/build/migrate-to-built-in-kotlin.md "
            "references/android/build/releases/agp-9-0-0-release-notes.md references/buildconfig.md "
            "references/ksp-kapt.md references/paparazzi-gradle-9.md references/recipes.md"),
        ("devtools/android-cli", "Usar Android CLI",
            "56518548c2a6a6c60547de72538027b6cbd539ec565cda382b479de084dfdd69"),
        ("cars/android-for-cars-parked-apps", "Apps para coches estacionados",
            "33e659459981f57ce57b2467f12961591a6d804cd860bb2733eb8d0c97dea319",
            "references/android/docs/quality-guidelines/car-app-quality/index.md"),
        ("security/android-intent-security", "Permisos de intents",
            "7d404335d645bb2129ce22802cc931c2cd4de2777410f218961f555e61ac566a"),
        ("security/android-jni-security", "Seguridad en JNI",
            "53ccdf852dba3066bc42c99a17ed3d2df257af5c4c291b1d087f409d170f1c95",
            "references/android/ndk/guides/jni-tips.md "
            "references/android/privacy-and-security/risks/hardcoded-cryptographic-secrets.md "
            "references/android/privacy-and-security/risks/use-of-native-code.md"),
        ("security/android-permissions-security", "Permisos de Android",
            "d64ada670b7679d2613c3cfb57589ebfaef4e724207c268efdf564a8326b477b",
            "references/android/guide/topics/manifest/permission-element.md "
            "references/android/guide/topics/permissions/overview.md "
            "references/android/privacy-and-security/risks/sender-of-pending-intents.md "
            "references/android/training/data-storage/shared/photo-picker/index.md "
            "references/android/training/permissions/requesting.md"),
        ("performance/anr-audit-and-fix", "Investigar bloqueos ANR",
            "cefb5c813ad75204970054a02c553c2d061ee6123d96ef6d963f2c87071e1ce0",
            "references/anr_trace_report_template.md references/risk_analysis_guide.md "
            "references/trace_analysis_guide.md"),
        ("device-ai/appfunctions", "Funciones de apps",
            "d1adb4f9856b8174aa2eed20ac1d5e9d574b141d9d183a6a96888e209ab69bba",
            "references/adb-interaction-testing.md references/context.md "
            "references/feature-discovery-analysis.md references/implementation-configuration.md "
            "references/kdoc-refinement-optimization.md references/migrate-to-service-entry-point.md"),
        ("performance/bitmap-memory-analyzer", "Memoria de imágenes",
            "9c31f51c2c379fbb1f7b16157d462a8e26ce509f4b869f4df047d596662b0090",
            "references/android/develop/ui/views/appwidgets/index.md "
            "references/android/google/play/vitals/bitmap-memory-usage.md "
            "references/android/google/play/vitals/index.md "
            "references/android/topic/performance/memory/bitmaps.md "
            "references/android/topic/performance/tracing/profiling-manager/how-to-capture.md "
            "references/bitmap-inefficiency-taxonomy.md references/common-memory-defects.md "
            "references/companion-skills-and-ci.md references/findings.md references/hardware-matrix.md "
            "references/image-loaders.md references/perfetto-agent-workflows.md"),
        ("camera/camerax", "Integrar CameraX",
            "4eac3bdf868627b92f274e15ff39a8e998979b25a20569fa7b3bc1a139e9a288",
            "references/camera1-to-camerax.md references/camera2-to-camerax.md "
            "references/expert-blueprints.md references/foldables.md references/immutability.md "
            "references/low-light.md references/mlkit-spatial.md references/modern-apis.md "
            "references/testing.md references/thermals.md references/wear-os.md references/xr.md"),
        ("identity/digital-credentials/credential-holder", "Guardar credenciales digitales",
            "ff0bacbc6c284c12c4676f9e283b6592f764b0d5f67bbb03cc9aeac392baf256",
            "references/android/identity/digital-credentials/credential-holder/about-storing-digital-credentials.md "
            "references/android/identity/digital-credentials/credential-holder/handle-credential-issuance.md "
            "references/android/identity/digital-credentials/credential-holder/present-credentials.md"),
        ("identity/digital-credentials/credential-issuer", "Emitir credenciales digitales",
            "7df749416cd37b095610fa5844e0a39f236eb8af7550fbf17a11aa4d7bb2e182",
            "references/android/identity/digital-credentials/credential-issuer/issue-credentials.md "
            "references/android/identity/digital-credentials/credential-issuer/keystore-attestation.md "
            "references/android/identity/digital-credentials/index.md"),
        ("identity/digital-credentials/credential-verifier", "Verificar credenciales digitales",
            "8a8fcfc6234ae7ad1d2181e891c759677cba1bcd4df20693cdc84c8037846b45",
            "references/android/identity/digital-credentials/credential-verifier/request-credential.md "
            "references/android/identity/digital-credentials/credential-verifier/webview-request.md "
            "references/android/identity/digital-credentials/index.md "
            "references/android/identity/digital-credentials/trust-safety.md"),
        ("xr/display-glasses-with-jetpack-compose-glimmer", "Interfaces para gafas con Glimmer",
            "ce0a81474ccc81f79e38735700061305212beb5b132569517deab5d37ec67bd9",
            "references/android/design/ui/ai-glasses/guides/interaction/inputs.md "
            "references/android/develop/xr/jetpack-xr-sdk/glasses/first-activity.md "
            "references/android/develop/xr/jetpack-xr-sdk/glasses/notifications/behavior.md "
            "references/android/develop/xr/jetpack-xr-sdk/glasses/notifications/start-activity.md "
            "references/button-samples-source.md references/button-source.md "
            "references/card-samples-source.md references/card-source.md references/deptheffect-source.md "
            "references/deptheffectlevels-source.md references/glimmersansflextypography-source.md "
            "references/glimmertheme-source.md references/icon-source.md references/iconbutton-source.md "
            "references/iconsizes-source.md references/list-source.md references/listitem-source.md "
            "references/liststate-source.md references/material-hct-source.md "
            "references/projectedcontext-source.md references/stack-source.md "
            "references/stackitemscope-source.md references/stackstate-source.md references/surface-source.md "
            "references/titlechip-samples-source.md references/titlechip-source.md"),
        ("system/edge-to-edge", "Contenido de borde a borde",
            "a6a32c77cc3e75528b6d3f05daafd94a71f19713fa3a7463c7f3b77a409ba6bb"),
        ("jetpack-compose/ink/ink-app-builder", "Crear apps de dibujo",
            "25b7b019d4c48833ee6e5a5172a7eab49be3165ab5531453a198ef4d05c994e1",
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-brush-apis.md "
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-draw-stroke.md "
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-geometry-apis.md "
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-setup.md "
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-state-preservation.md "
            "references/drawing-and-brushes.md references/editing-and-architecture.md "
            "references/persistence-and-advanced.md"),
        ("jetpack-compose/ink/ink-custom-brush-builder", "Crear pinceles de Ink",
            "b9c656082f3c1b885f97bbe69099981e19ffb6e6a890d36d72e48aa50cda679d",
            "references/android/develop/ui/compose/touch-input/stylus-input/ink-api-brush-apis.md "
            "references/brush-behaviors.md references/brush-structure.md references/examples.md "
            "references/textures-and-serialization.md"),
        ("migration/ios-to-android", "Migrar de iOS a Android",
            "2a78f6ec92dd56026b34cf4da1bc59c6095432f538db430c127ce5faa8ea3319",
            "references/analysis-and-project-audit.md references/architecture-and-viewmodels.md "
            "references/background-tasks-workmanager.md references/bluetooth-ble.md "
            "references/camera-camerax.md references/database-coredata-to-room.md "
            "references/dependencies-and-concurrency.md references/dependency-injection-hilt.md "
            "references/health-connect.md references/in-app-billing.md references/location-fusedprovider.md "
            "references/navigation-compose.md references/permissions-runtime.md "
            "references/preferences-datastore.md references/project-setup-and-gradle.md "
            "references/push-notifications-fcm.md references/resources-and-assets.md "
            "references/screenshots-screengrab.md references/state-and-reactive-flows.md "
            "references/testing-unit-and-compose.md references/ui-animations.md "
            "references/ui-layout-swiftui-to-compose.md"),
        ("jetpack-compose/jetpack-compose-performance", "Rendimiento de Compose",
            "0f2f8fb3166f6a41c487751c8a55dfa16a50975d2e87d5181053e75d06ebfc30",
            "references/android/develop/ui/compose/custom-modifiers.md "
            "references/android/develop/ui/compose/performance/backwards-write.md "
            "references/android/develop/ui/compose/performance/stability/strongskipping.md "
            "references/animation.md references/effects-and-threading.md references/graphics-performance.md "
            "references/layouts.md references/lazy-layouts.md references/state-and-stability.md"),
        ("tv/leanback-to-compose-tv-migration", "Migrar la TV a Compose",
            "3977000bc2a68f0c09f978cc1b6ba09349ff359c061ad173bebe9558a30d0b7c",
            "references/android/training/tv/get-started/navigation.md "
            "references/android/training/tv/playback/compose/browse.md "
            "references/android/training/tv/playback/compose/index.md"),
        ("device-ai/litert/litert-lm", "Modelos de lenguaje con LiteRT",
            "8ae54840664a727aefd9ea02e4a5dd68358e7cbc26bd877827bbc86a3fa505a9",
            "references/android/google/play/on-device-ai.md references/get-a-model.md"),
        ("device-ai/litert/litert-runtime", "Ejecutar modelos con LiteRT",
            "b9d0a78c5d8f1f305c1ced8f6cf07fc04f91ee85435ec9ec0a6bfbf4c41c5929",
            "references/android/google/play/on-device-ai.md references/migration.md "
            "references/play-services.md references/verify.md"),
        ("media/media3-cast-integration", "Transmitir con Media3 y Cast",
            "2c34d4fa667ec1f15e7b3a778c55a0b53d1f8b40108afbb96c0a7760bbec972b",
            "references/android/media/media3/cast/create-castplayer.md "
            "references/android/media/media3/cast/customize-castoptions.md "
            "references/android/media/media3/cast/index.md"),
        ("jetpack-compose/migration/migrate-xml-views-to-jetpack-compose", "Migrar vistas XML a Compose",
            "e5c59c1b48fbe30b38ab4ff8bde5ea00f5b53c2945286f36dced4ce86ed56a79",
            "references/analysis-of-the-project-and-layout.md "
            "references/android/develop/ui/compose/designsystems/migrate-xml-theme-to-compose.md "
            "references/android/develop/ui/compose/migrate/interoperability-apis/compose-in-views.md "
            "references/android/develop/ui/compose/migrate/interoperability-apis/views-in-compose.md "
            "references/android/develop/ui/compose/setup-compose-dependencies-and-compiler.md "
            "references/identify-optimal-xml-candidate.md references/xml-layout-migration.md"),
        ("device-ai/ml-kit-genai-decision", "Elegir una API de IA de ML Kit",
            "9185647541fa8fda27fad2bfb573f7989a93481fc7fe4dfe195bb92508e552ca",
            "references/api-contracts.md references/edge-triage-and-calibration.md "
            "references/error-handling.md"),
        ("device-ai/ml-kit-genai-embedding", "Vectores con ML Kit",
            "e0df30d078a4d228d5902eb99821a56f53c8fdb3a30b1fd1eece631d7ae6f522",
            "references/android/ai/gemini-nano/index.md"),
        ("device-ai/ml-kit-genai-prompt-api", "Prompts con ML Kit",
            "0189987e068d04f4da2e92a23e6b4c00b0c53292f552bf92152634f682c2c8e2",
            "references/function-calling.md references/get-started.md references/prefix-caching.md "
            "references/prompt-design.md references/prompt-optimization.md references/structured-output.md "
            "references/system-instructions.md"),
        ("device-ai/mlkit-agent-api", "Agentes de ML Kit",
            "9243331386dfb3243470312600dd85eb8b86378cac31f8367ba7f5402e251d66",
            "references/session_lifecycle.md references/tools_and_functions.md"),
        ("navigation/navigation-3", "Navegar con Navigation 3",
            "297055f09bb3761b2c1a565176d4b3f0bf2e3ed0c7b498b9f8619b34179a463d",
            "references/android/guide/navigation/navigation-3/index.md "
            "references/android/guide/navigation/navigation-3/migration-guide.md "
            "references/android/guide/navigation/navigation-3/recipes/animations.md "
            "references/android/guide/navigation/navigation-3/recipes/basic.md "
            "references/android/guide/navigation/navigation-3/recipes/basicdsl.md "
            "references/android/guide/navigation/navigation-3/recipes/basicparcelable.md "
            "references/android/guide/navigation/navigation-3/recipes/basicsaveable.md "
            "references/android/guide/navigation/navigation-3/recipes/bottomsheet.md "
            "references/android/guide/navigation/navigation-3/recipes/common-ui.md "
            "references/android/guide/navigation/navigation-3/recipes/conditional-transitions.md "
            "references/android/guide/navigation/navigation-3/recipes/conditional.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-compositefilter.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-custommatcher.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-deeplinkkey.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-serializer.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-staticuri.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-syntheticbackstack.md "
            "references/android/guide/navigation/navigation-3/recipes/deeplinks-uriarguments.md "
            "references/android/guide/navigation/navigation-3/recipes/dialog.md "
            "references/android/guide/navigation/navigation-3/recipes/dialogscenedecorator.md "
            "references/android/guide/navigation/navigation-3/recipes/dynamicfeature.md "
            "references/android/guide/navigation/navigation-3/recipes/interop.md "
            "references/android/guide/navigation/navigation-3/recipes/lifecycle-owner.md "
            "references/android/guide/navigation/navigation-3/recipes/material-listdetail.md "
            "references/android/guide/navigation/navigation-3/recipes/material-supportingpane.md "
            "references/android/guide/navigation/navigation-3/recipes/modular-hilt.md "
            "references/android/guide/navigation/navigation-3/recipes/modular-koin.md "
            "references/android/guide/navigation/navigation-3/recipes/multiple-backstacks.md "
            "references/android/guide/navigation/navigation-3/recipes/navscenedecorator.md "
            "references/android/guide/navigation/navigation-3/recipes/passingarguments.md "
            "references/android/guide/navigation/navigation-3/recipes/results-event.md "
            "references/android/guide/navigation/navigation-3/recipes/results-serializable.md "
            "references/android/guide/navigation/navigation-3/recipes/results-state.md "
            "references/android/guide/navigation/navigation-3/recipes/retain.md "
            "references/android/guide/navigation/navigation-3/recipes/scenes-listdetail.md "
            "references/android/guide/navigation/navigation-3/recipes/scenes-twopane.md "
            "references/android/guide/navigation/navigation-3/recipes/sharedviewmodel.md "
            "references/android/guide/navigation/type-safe-destinations.md"),
        ("navigation/navigation-event", "Eventos de navegación",
            "fc30d73b455eacd18b5de386416648fd107a680763d039239bc57fa402df9949",
            "references/android/guide/navigation/navigation-event/dispatcher.md "
            "references/android/guide/navigation/navigation-event/handle-back.md "
            "references/android/guide/navigation/navigation-event/index.md "
            "references/android/guide/navigation/navigation-event/setup.md"),
        ("identity/digital-credentials/phone-number-verification", "Verificar números de teléfono",
            "3c8d2d3f25d9528291e6a1e2139a96e911fbe6067c94e34c34ba5e44e2e5c88b",
            "references/android/identity/digital-credentials/credential-verifier/about-verifying-phone-numbers.md "
            "references/android/identity/digital-credentials/implement-phone-number-verification.md"),
        ("xr/projected-hardware", "Acceso a hardware proyectado",
            "f11279f60f3d1d66a18702da52a5ea1383fb6fbb5fb5c9c70f31e6cf40b166b2",
            "references/android/develop/xr/jetpack-xr-sdk/access-hardware-projected-context.md "
            "references/android/develop/xr/jetpack-xr-sdk/glasses/check-availability.md "
            "references/android/develop/xr/jetpack-xr-sdk/glasses/support-different-types.md "
            "references/android/develop/xr/jetpack-xr-sdk/request-hardware-permissions.md"),
        ("identity/restore-credentials", "Restaurar credenciales",
            "7af443ca3c570479716881575e1f356a557ba859702c3badf45d3388c78b6944",
            "references/android/develop/background-work/background-tasks/persistent/getting-started/define-work.md "
            "references/android/develop/background-work/background-tasks/persistent/index.md "
            "references/android/guide/topics/manifest/application-element.md "
            "references/android/identity/credential-manager/index.md "
            "references/android/identity/data/autobackup.md "
            "references/android/identity/passkeys/create-passkeys.md "
            "references/android/identity/passkeys/index.md "
            "references/android/identity/passkeys/sign-in-with-passkeys.md "
            "references/android/identity/sign-in/credential-manager-troubleshooting-guide.md "
            "references/android/identity/sign-in/restore-credentials.md "
            "references/android/identity/sign-in/test-restore-credentials.md "
            "references/android/studio/preview/backup-restore-testing.md"),
        ("testing/testing-setup", "Preparar pruebas de Android",
            "e1cf681da498a574dd617dc86b5fbc390d53a8f913d391546269bd62b1e9e0ca",
            "references/android/develop/ui/compose/testing/common-patterns.md "
            "references/android/studio/preview/compose-screenshot-testing-with-testsuites.md "
            "references/android/studio/preview/compose-screenshot-testing.md "
            "references/android/training/dependency-injection/hilt-testing.md"),
        ("identity/verified-email", "Correo verificado",
            "dfd88808ce1259c31beb7ed61854bb8a41b6fdfb6f7306c7135c6f86e75e842f",
            "references/android/identity/credential-manager/index.md "
            "references/android/identity/digital-credentials/credential-verifier/request-credential.md "
            "references/android/identity/digital-credentials/email-verification-implementation.md "
            "references/android/identity/digital-credentials/email-verification.md "
            "references/android/identity/digital-credentials/index.md "
            "references/android/identity/passkeys/create-passkeys.md "
            "references/android/identity/sign-in/credential-manager-webview.md"),
        ("wear/wear-widgets", "Widgets de Wear OS",
            "a5e37420523a6442553a293f4551e4a6010a0fd0843bb815f0997ab0a75d61cc",
            "references/previews-and-testing.md references/remote-compose-layouts.md "
            "references/state-and-actions.md references/widget-service-and-manifest.md"),
    ),
    "AWS CLI v2": collection(
        "aws/agent-toolkit-for-aws", "aab2ced90d3e14d020b6d8924112920268eceb08",
        ("skills/core-skills/aws-auth", "Autenticación en AWS",
            "a55c3d6e2b197722e937076d9703377aebef4bafd3fdc259b0b761c1753e4501",
            "references/api-authorization.md references/identity-pools.md references/lambda-triggers.md "
            "references/managed-login-oauth.md references/passkeys.md references/threat-protection.md "
            "references/tokens-and-sessions.md references/troubleshooting.md references/user-pools.md"),
        ("skills/core-skills/aws-billing-and-cost-management", "Facturación y costes",
            "de5136d16c6a6e796647c75a31af42b6a6446b175f1bcebf46cb5402091882ec",
            "references/budgets.md references/cost-audit.md references/cost-explorer.md "
            "references/cost-optimization-hub.md references/cur-athena.md "
            "references/deterministic-calculations.md references/ebs-optimization.md "
            "references/ec2-rightsizing.md references/free-tier.md references/lambda-optimization.md "
            "references/pricing-lookup.md references/rds-optimization.md references/reserved-instances.md "
            "references/savings-plans.md references/service-optimization.md"),
        ("skills/core-skills/aws-cdk", "Crear infraestructura con CDK",
            "7cd24f0984897342af1a4afca562340bcaa7ea6378378c127d89d4546d11f55c",
            "references/bootstrap-and-project-setup.md references/compliance-and-drift.md "
            "references/construct-patterns.md references/fast-deployments.md references/import-and-migrate.md "
            "references/refactor-and-prevent-replacement.md references/troubleshooting-credentials.md "
            "references/troubleshooting-deployment.md references/troubleshooting-synth.md "
            "references/v1-to-v2-migration.md"),
        ("skills/core-skills/aws-cdk-blocks", "Componentes para CDK",
            "25f8ac5ca6ec1514ad7c778ed2f77201e8555e9a9a25ce1a38a031db0ad81679",
            "references/custom-block.md references/deploying.md references/existing-cdk-app.md "
            "references/existing-project.md references/migrating-from-aws-blocks.md "
            "references/native-clients.md references/security.md"),
        ("skills/core-skills/aws-compute", "Elegir servicios de cómputo",
            "006a7477efa1593fde5152f927a2b8b82dbe2080fd75957dbd1c85b9d57db011",
            "references/ami-management.md references/auto-scaling.md references/instance-selection.md "
            "references/provisioning.md references/systems-manager.md references/troubleshooting.md"),
        ("skills/core-skills/aws-containers", "Ejecutar contenedores",
            "6d87fbe26ad5b56b812aaa96277bc005470797cf17b8a27e23b9684becf25909",
            "references/action-logs.md references/beanstalk-configuration.md "
            "references/beanstalk-platforms.md references/beanstalk.md references/ecr.md "
            "references/ecs-gateway.md references/ecs-gpu-sharing.md references/ecs-isolated-tasks.md "
            "references/ecs-managing-compute.md references/ecs-workloads.md references/ecs.md "
            "references/eks-auto-mode.md references/eks-capabilities.md references/eks-control-plane.md "
            "references/eks-load-balancer-controller.md references/eks-managing-compute.md "
            "references/eks-networking.md references/eks.md"),
        ("skills/core-skills/aws-database", "Elegir bases de datos",
            "706ab18d91d767181283a35f47b81394f9f22631865596c3af340999b7b5e316",
            "assets/aurora-dsql.md assets/aurora-mysql.md assets/aurora-postgresql.md assets/documentdb.md "
            "assets/dynamodb.md assets/elasticache.md assets/keyspaces.md assets/memorydb.md "
            "assets/neptune.md assets/odb-aws.md assets/rds-db2.md assets/rds-mariadb.md assets/rds-mysql.md "
            "assets/rds-oracle.md assets/rds-postgresql.md assets/rds-sqlserver.md assets/timestream.md "
            "references/handoff.md references/report-issue.md references/select.md"),
        ("skills/core-skills/aws-deployment", "Automatizar despliegues",
            "eeb0195fca1de32f48273fd927b7dd8f4f75d623f1d4a284682fd965a0065445",
            "references/codeartifact.md references/codebuild.md references/codeconnections.md "
            "references/codedeploy.md references/codepipeline.md references/troubleshooting.md"),
        ("skills/core-skills/aws-emulator", "Usar el emulador de AWS",
            "73e8d0d1fee96aafd8493428ac2b582a103c71c0ca3b19c212e01b9bde33707c",
            "references/compatibility-check.md references/compatibility-classify-traces.md "
            "references/compatibility-find-usage.md references/connect.md references/container.md "
            "references/linux-package.md references/rust-embedded.md references/troubleshooting.md"),
        ("skills/core-skills/aws-iam", "Control de acceso IAM",
            "c23d01a47a07231600d33ae36c9b47460932684d6137b894571622e6ff4a03a1",
            "references/aws-iam-policy-generation.md references/aws-iam-role-management.md "
            "references/common-pitfalls.md references/service-authorization.md"),
        ("skills/core-skills/aws-investigation", "Diagnosticar incidentes",
            "4ea3f26c85e527b1e8958d6f36e08498b9cefa6af888073f6cd1d2bec7ef1922",
            "references/completeness-and-root-cause.md references/data-investigation.md "
            "references/deployed-artifacts.md references/multi-service-logs.md"),
        ("skills/core-skills/aws-messaging-and-streaming", "Mensajes y flujos de datos",
            "1afe31dddcedda4294d03446f541419dea781a2870505ca21d15f481ecd43e90"),
        ("skills/core-skills/aws-networking", "Diseñar redes",
            "2d0ee3d1adbe50b3c4cb14d23f9baa4376c4ce6d396806c3cf7d807df94e7b75"),
        ("skills/core-skills/aws-sdk-usage", "Integrar SDK de AWS",
            "71647f9a1aa42a840b8241b60c02709c64e47dc81160e43523f923aaa122b8b2",
            "references/java/client-configuration.md references/java/dependencies.md "
            "references/java/overview.md references/java/s3.md references/java/sqs-batching.md "
            "references/java/startup.md references/java/waiters.md references/javascript/clients.md "
            "references/javascript/credentials.md references/javascript/dynamodb.md "
            "references/javascript/error-handling.md references/javascript/http-and-retries.md "
            "references/javascript/lambda.md references/javascript/overview.md "
            "references/javascript/performance.md references/javascript/requests.md "
            "references/javascript/s3.md references/javascript/schemas.md references/javascript/sigv4a.md "
            "references/javascript/typescript.md references/python/clients.md "
            "references/python/configuration.md references/python/credentials.md "
            "references/python/dynamodb.md references/python/error-handling.md references/python/overview.md "
            "references/python/pagination.md references/python/s3.md references/python/waiters.md "
            "references/swift/clients.md references/swift/credentials.md references/swift/operations.md "
            "references/swift/overview.md references/swift/s3.md"),
        ("skills/core-skills/aws-storage", "Elegir almacenamiento",
            "5dc1d733ac425430bfcec1e6cd294998809a0224e43c2903518319a8f6fd3cd0",
            "references/data-movement-and-protection-knowledge.md references/ebs-knowledge.md "
            "references/efs-knowledge.md references/fsx-lustre-knowledge.md references/fsx-ontap-knowledge.md "
            "references/fsx-openzfs-knowledge.md references/fsx-windows-knowledge.md "
            "references/s3-express-knowledge.md references/s3-files-knowledge.md "
            "references/s3-general-purpose-knowledge.md references/s3-tables-knowledge.md "
            "references/s3-vectors-knowledge.md"),
        ("skills/core-skills/signing-in-to-aws", "Inicio de sesión en AWS",
            "80fd0310270cc4272b88e12d05d7b0be2d8e4cb8a73935cd3f4b4d0121f4d87c"),
    ),
    "Cloudflare": collection(
        "cloudflare/skills", "632f781b4a1f889050af7dbf70e83375135ba1ad",
        ("skills/agents-sdk", "Crear agentes",
            "3d084695b17b031816a51809a18bea1a4cdbd051c50f932c38de81d20231f997",
            "references/browse-the-web.md references/callable.md references/client-sdk.md "
            "references/codemode.md references/configuration.md references/durable-execution.md "
            "references/email.md references/human-in-the-loop.md references/mcp.md "
            "references/observability.md references/queue-retries.md references/routing.md "
            "references/server-driven-messages.md references/skill-feedback.md references/state-scheduling.md "
            "references/streaming-chat.md references/think.md references/voice.md references/webhooks-push.md "
            "references/workflows.md"),
        ("skills/artifacts", "Almacenar artefactos",
            "0975cae12b457d086f64b05a461e8ecbfeafdc070761b3227902481ba69470f1",
            "references/skill-feedback.md"),
        ("skills/basin", "Usar Basin",
            "0240da04e84e59199aff12b66db5185b09eb4d81d3aedc26472492ce20d050cb",
            "references/catalog/README.md references/catalog/api.md references/catalog/configuration.md "
            "references/catalog/gotchas.md references/catalog/patterns.md references/pipelines/README.md "
            "references/pipelines/api.md references/pipelines/configuration.md "
            "references/pipelines/gotchas.md references/pipelines/patterns.md references/skill-feedback.md "
            "references/sql/README.md references/sql/api.md references/sql/configuration.md "
            "references/sql/gotchas.md references/sql/patterns.md"),
        ("skills/cf-cli", "Usar la CLI cf",
            "6db43800f3f0371123a8d28933b2eb137411c48c8a876304a33c54110b177d3b",
            "references/skill-feedback.md"),
        ("skills/cloudflare-app-bootstrap", "Iniciar una aplicación",
            "81868d371d40f4f2b5cc2286fe41a8c99d8e5685307a5faa4169b37a8821e140",
            "references/skill-feedback.md"),
        ("skills/cloudflare-email-service", "Configurar correo",
            "7b456faac5538060f5d94111e9979af7a7b60799aaed39602c5d43fef24046f5",
            "references/cli-and-mcp.md references/deliverability.md references/rest-api.md "
            "references/routing.md references/sending.md references/skill-feedback.md"),
        ("skills/cloudflare-one", "Administrar Cloudflare One",
            "45b32d9cac525ec58a82064d351bb1b2a93444ad28bfb489e46ed9fd54c65365",
            "references/skill-feedback.md"),
        ("skills/cloudflare-one-migrations", "Migrar a Cloudflare One",
            "ea4a24c3f9f0f78b897aaae49ff71e8e3a2b77411289f64cbaa4094e6f592a2e",
            "references/skill-feedback.md"),
        ("skills/durable-objects", "Coordinar Durable Objects",
            "3a7d5e1d8fb2a083291616555195ee1eefa6a2da58d823a8addd766e0af0da7c",
            "references/rules.md references/skill-feedback.md references/testing.md references/workers.md"),
        ("skills/flagship", "Configurar Flagship",
            "8e0c70f7598f4935e192c16318048186459735b2fbc3e666029e3e74bd658ab4",
            "references/skill-feedback.md"),
        ("skills/frameworks-on-cloudflare", "Elegir un framework",
            "9e9cb7fc8e26a7c90bb0adb6de59efee4ed1069e2f323d949d868b916069e76b",
            "references/skill-feedback.md"),
        ("skills/gateway-workers", "Trabajar con Gateway Workers",
            "e00daac88b1d18c68f3bd762e432f6a7f285ab63c3d8e62915d54a253c154443",
            "references/skill-feedback.md"),
        ("skills/k2", "Trabajar con K2",
            "93857ee66ac4a19bc0583140490da6880d1b64c68aec65f4f4dd814e167c0f6a",
            "references/skill-feedback.md"),
        ("skills/nextjs-on-cloudflare", "Publicar aplicaciones Next.js",
            "5558002e0797f0de7520b9f83aa440b175afb29fc31f816804c8869be8300df9",
            "references/skill-feedback.md"),
        ("skills/programmable-flow-protection", "Protección de flujos",
            "5528be05906a80b71a245781f7c25911f6ac22846c717c6e6b65c72999345c2d",
            "references/skill-feedback.md"),
        ("skills/sandbox-migrate-to-next", "Migrar a Sandbox Next",
            "0db95ad86389dff3c97959231e6f19925d3c1550479e7315c5c09d8ab302dfe6",
            "references/skill-feedback.md"),
        ("skills/sandbox-next", "Usar Sandbox Next",
            "8997dbfc6185268f3fe22269ae2344c2f5961277244342f3b8b5baa424246f9d",
            "references/api-quick-ref.md references/examples.md references/skill-feedback.md"),
        ("skills/sandbox-stable", "Usar Sandbox estable",
            "03272bea579ac71eda396e4df4a57ef3796ba1e806cd33ed7333a55933737ad2",
            "references/skill-feedback.md"),
        ("skills/web-perf", "Medir el rendimiento web",
            "91e3614f3cf8394eb6087c29687f994e3220291815fe8edd4263125318d8defa",
            "references/skill-feedback.md"),
        ("skills/workers-best-practices", "Buenas prácticas para Workers",
            "3b797e682ef700e5da5e205709c5626a47c0b0bf1060b9d0a6d3ab995652a18e",
            "references/configuration.md references/platform-apis.md references/runtime-patterns.md "
            "references/skill-feedback.md"),
        ("skills/workers-development", "Desarrollar Workers",
            "90f1885d25c2f2bdd4af5e07a1317e27381e4fa6a7fe4a2eba2392930aee81c8",
            "references/skill-feedback.md"),
        ("skills/workers-profiling", "Analizar rendimiento de Workers",
            "6cb653dd79e2b5de86a59136591117ccd9de64b0ad02533df119b32933577887",
            "references/skill-feedback.md"),
        ("skills/wrangler", "Usar Wrangler",
            "95ccdf63622bf0515b6fd2a0c2f6ceea6cd148000bc644953a6e2f6b711f2a5c",
            "references/skill-feedback.md"),
    ),
    "Codex": collection(
        "openai/skills", "49f948faa9258a0c61caceaf225e179651397431",
        ("skills/.curated/cli-creator", "Diseñar herramientas de terminal",
            "e32797bcb6fbd8f42e300d994886b12f8e303090dc9fe9585f366428bfc607a4",
            "references/agent-cli-patterns.md"),
        ("skills/.curated/define-goal", "Definir objetivos medibles",
            "45db71a9fc7b4e5bf753dd0df0b03fa13cc642a30ea3769f4c5d1c81d50b418e"),
    ),
    "Firebase": collection(
        "firebase/agent-skills", "0cda37b501bfe644b95e821bbf872de4f6efe820",
        ("skills/extension-to-functions-codebase", "Migrar extensiones a Functions",
            "08e96d4bbe3a41dc99e4d3f7b546a44af38049381ed46b47198df0c7af483893",
            "references/configuration-migration.md references/destructuring-shim.md "
            "references/signature-mapping.md"),
        ("skills/firebase-ai-logic-basics", "Integrar AI Logic",
            "0f9623fdd3bd79ea60aaed7f5fa40bed12df14deeb72d3fcd3e11d779b561776",
            "references/sdk/capabilities/chat.md references/sdk/capabilities/function_calling.md "
            "references/sdk/capabilities/image_generation.md references/sdk/capabilities/multimodal_input.md "
            "references/sdk/capabilities/on_device_hybrid.md references/sdk/capabilities/search_grounding.md "
            "references/sdk/capabilities/streaming.md references/sdk/capabilities/structured_output.md "
            "references/sdk/capabilities/text_generation.md references/sdk/capabilities/text_to_speech.md "
            "references/sdk/setup/android_setup.md references/sdk/setup/flutter_setup.md "
            "references/sdk/setup/ios_setup.md references/sdk/setup/web_setup.md"),
        ("skills/firebase-analytics", "Analizar eventos",
            "dc0ec3d7ab2443b62663aab5ccd47a94e12e5066c0dfe33a3d9a1050ac236a6e",
            "references/android_screen_views.md references/android_setup.md references/ios_screen_views.md "
            "references/ios_setup.md"),
        ("skills/firebase-app-hosting-basics", "Alojar aplicaciones dinámicas",
            "01f2a16deccaf0b01d676fcdd3b68f3a941fcbf1ffab8cf561fd1a46ee41d559",
            "references/configuration.md references/emulation.md"),
        ("skills/firebase-auth-basics", "Autenticar usuarios",
            "e4701321cdb88c60618791fcfc0e03948708f10fa9d35a6da6ab26c8b62acaeb",
            "references/client_sdk_android.md references/client_sdk_web.md references/flutter_setup.md "
            "references/ios_setup.md references/security_rules.md"),
        ("skills/firebase-basics", "Comenzar con Firebase",
            "e7a13eef1aa7c58941382725060fc0611cb7772a7d9d736028ee38655350c62f",
            "references/android_setup.md references/firebase-cli-guide.md references/firebase-service-init.md "
            "references/flutter_setup.md references/ios_setup.md references/local-env-setup.md "
            "references/refresh/android_studio.md references/refresh/antigravity.md "
            "references/refresh/claude.md references/refresh/gemini-cli.md references/refresh/other-agents.md "
            "references/setup/android_studio.md references/setup/antigravity.md "
            "references/setup/claude_code.md references/setup/cursor.md references/setup/gemini_cli.md "
            "references/setup/github_copilot.md references/setup/other_agents.md references/web_setup.md"),
        ("skills/firebase-crashlytics", "Diagnosticar cierres inesperados",
            "9b176795616bab76f31af07d80494076fb0042ae8aacefee42fa7fc5e0353c2d",
            "references/android_setup.md references/ios_setup.md references/web_setup.md"),
        ("skills/firebase-firestore", "Trabajar con Firestore",
            "60015b5253c236ca1f6ec35ef83672b6e3c26304d3ed6edfee272495beb8b575",
            "references/enterprise/android_sdk_usage.md references/enterprise/data_model.md "
            "references/enterprise/flutter_setup.md references/enterprise/indexes.md "
            "references/enterprise/ios_setup.md references/enterprise/provisioning.md "
            "references/enterprise/python_sdk_usage.md references/enterprise/web_sdk_usage.md "
            "references/standard/android_sdk_usage.md references/standard/flutter_setup.md "
            "references/standard/indexes.md references/standard/ios_setup.md "
            "references/standard/provisioning.md references/standard/web_sdk_usage.md"),
        ("skills/firebase-hosting-basics", "Publicar sitios web",
            "cecda53d2945494eeb021fe22a2b37881eba6549dcd7e4c405079aa4442765d7",
            "references/configuration.md references/deploying.md"),
        ("skills/firebase-remote-config-basics", "Configurar Remote Config",
            "ccfa22927e2d94be8598680e459e9d72740b975784487a46a2dcb2dd881bd9be",
            "references/android_setup.md references/ios_setup.md"),
        ("skills/firebase-security-rules-auditor", "Revisar reglas de acceso",
            "6781b4a99d7be474d47d85c3b09315a61cb03b7820d986ac2899be2516d484c6"),
        ("skills/firebase-ssr", "Renderizar en servidor",
            "f8f8bcfed33d6d67ea1c6883c82845b4c8eb75d948bfb9ca0d8ac51fadb48e63",
            "references/angular-ssr.md references/nextjs.md references/react-router.md "
            "references/token-transport.md"),
        ("skills/firestore-rules-creation", "Crear reglas de Firestore",
            "11b9f166f1c9843cadb42d988747d9ef4df71f98d7474635e95c7bcfb1b55504"),
    ),
    "Git y GitHub": collection(
        "github/gh-aw", "a2d91a1c4b470235449a68215ce29bd7b9fa1d36",
        (".github/skills/agentic-workflows", "Automatizar flujos con gh aw",
            "e758aaa2fcfd511b25bf010476da24d17d5ac80f396b37053785d7ac4e1743cc"),
        (".github/skills/custom-agents", "Definir agentes",
            "7054ef4686de9b9a6b34569d1b54b1e5649e4f338f201eba83274a248850fe04"),
        (".github/skills/debugging-workflows", "Diagnosticar flujos de GitHub",
            "6b5ed77e88c0911931b5562f034d9d25c5ec9f150f92329fa85f5392748aa8e5"),
        (".github/skills/gh-agent-session", "Consultar sesiones de agentes",
            "a27eee21dd03cdfb95c1b168d57e3c8c305091811f3eb32d64f8560cfa54b740"),
        (".github/skills/gh-agent-task", "Gestionar tareas de agentes",
            "095c026500220ff2d9863dd97919a5ed11ce2c1d8e4e4443b74fba3e8b7d35af"),
        (".github/skills/github-script", "Usar GitHub Script",
            "6ed92685147200381e3a81cfdee4cd50032640f59acd485acf9d49948c0bd816"),
        (".github/skills/optimize-agentic-workflow", "Optimizar flujos de agentes",
            "3e24f3ef721fe5bb5424e86594939e0faab63bf71e6fc65a1d80207cac290035"),
        (".github/skills/review-agentic-workflows", "Revisar flujos de agentes",
            "a9d9b2d18e4a957ff737df3fb33a569ddebef4e181b68a51445c257a14112c93"),
    ),
    "Google Cloud CLI": collection(
        "google/skills", "aa26401c87c91299c5482fe141509b6f802979a5",
        ("skills/cloud/agent-platform-access-audit", "Revisar accesos a Agent Platform",
            "19e8292cec9f293f1f33def876fa2bdc22f352ec8ed1e337ffdd2a540ad0c3d6",
            "references/attribution.md references/audit-queries.md"),
        ("skills/cloud/agent-platform-architecture", "Diseñar arquitecturas de agentes",
            "bffc10dc7bd6e6a575be00c1604e19a6c80a2e3342568602b5828f9b56b30632",
            "references/agent_gateway_and_act.md references/agent_runtime_and_identity.md "
            "references/attribution.md references/egress_routing_and_swp.md "
            "references/governance_security_policies.md references/ingress_patterns_and_rewrites.md "
            "references/registry_and_federation.md references/topologies_and_project_layouts.md"),
        ("skills/cloud/agent-platform-endpoint-management", "Gestionar endpoints de modelos",
            "34511d6f2f7a9746c3bbb464ef85512b9ace7e8e77e798d80644bacdee43fe02",
            "references/attribution.md"),
        ("skills/cloud/agent-platform-migrate-from-ai-studio", "Migrar desde AI Studio",
            "c78af42bca43020035a52eba745415c34871e2e3c6a79c285e93331e46b6edb0",
            "references/attribution.md"),
        ("skills/cloud/agent-platform-model-registry", "Registrar modelos",
            "1d3790e301ab7730eea246c054d237ab0d1cfc1d67c707a82758901361444d27",
            "references/attribution.md"),
        ("skills/cloud/agent-platform-prompt-management", "Gestionar prompts",
            "050615d6fea24efcd5f4c68551ad8a10c3a7ce858c80e3206830400d3f0f5b9c",
            "references/attribution.md references/create.md"),
        ("skills/cloud/agent-platform-rag-engine-management", "Administrar RAG Engine",
            "78bd2f27bcabcbd4321a7f48dbb8ee59addbb5608ac65b99040a7d8277a98fc6",
            "references/attribution.md"),
        ("skills/cloud/agent-platform-troubleshooting", "Resolver fallos de agentes",
            "16f52184c9c7dd750afe3bcc72169bf6944e76f90716bf18c70b7ee17a2b4609",
            "references/agent-gateway.md references/agent-identity.md references/agent-registry.md "
            "references/attribution.md references/field-manual.md references/known-issues.md "
            "references/policies.md"),
        ("skills/cloud/agent-platform-tuning-management", "Gestionar ajustes de modelos",
            "18f7af9f875a0672193b619c985c3f0e6b7609a9763601d7c6cb66f6bcb35201",
            "references/attribution.md"),
        ("skills/cloud/alloydb-basics", "Empezar con AlloyDB",
            "c2154a03d0d407e979c3a2f73bccea29c8283a6ea2d6da499b67448f5fbd1c93",
            "references/attribution.md references/cli-usage.md references/core-concepts.md "
            "references/iac-usage.md references/iam-security.md references/mcp-usage.md"),
        ("skills/cloud/application-integration-authoring", "Diseñar integraciones de aplicaciones",
            "e1b0538928bbe240ac952c30e05b44e742d1beca093bdb7788f8eecd54a41db0",
            "references/attribution.md references/cicd-promotion.md references/integration-version-json.md "
            "references/rest-api-cheatsheet.md references/tasks-and-gotchas.md "
            "references/triggers-and-execution.md"),
        ("skills/cloud/application-integration-basics", "Empezar con Application Integration",
            "df52b2ab79327b30303497668effce6fe0cba9f595ad3ebeb88cacdbb092b4ca",
            "references/api-access.md references/attribution.md references/core-concepts.md "
            "references/iam-and-service-accounts.md references/limits.md "
            "references/provisioning-and-terraform.md"),
        ("skills/cloud/application-integration-troubleshooting", "Resolver fallos de integración",
            "c807b3e5fe515531543ba065de1abbadd18e37daba19e7a9083a50c88244ea91",
            "references/attribution.md references/common-errors.md references/connectors-health.md "
            "references/execution-states.md references/logging-and-monitoring.md references/suspensions.md"),
        ("skills/cloud/bigquery-basics", "Empezar con BigQuery",
            "67ea78287a22cf2ed3b8628f9aa89cb3ac1ffe2697baa38700094b18d0d3a40e",
            "references/attribution.md references/change-history.md references/cli-usage.md "
            "references/client-library-usage.md references/continuous-queries.md references/core-concepts.md "
            "references/iac-usage.md references/iam-security.md references/mcp-usage.md"),
        ("skills/cloud/bigquery-migration-validator", "Validar migraciones a BigQuery",
            "48549ca5f95587a2ce9d234749ed0e4d56a596c151170858020cc84ade99d672",
            "references/attribution.md references/cli.md references/configuration.md "
            "references/connections.md references/dialect_mapping.md references/investigation.md "
            "references/performance_tuning.md references/results.md references/troubleshooting.md"),
        ("skills/cloud/bigquery-observability", "Observar BigQuery",
            "c7891977a577dcd42fb9c34c1391e34e5e0bf77c20e37749f26a537e0d3bf29f",
            "references/attribution.md references/capacity_and_configuration_queries.md "
            "references/compute_capacity_billable.md references/compute_ondemand_billable.md "
            "references/job_performance_queries.md references/resource_contention_queries.md "
            "references/schema_compute.md references/schema_others.md references/schema_storage.md "
            "references/storage_footprints.md"),
        ("skills/cloud/bigquery-optimization", "Optimizar consultas de BigQuery",
            "96b9c3573d336b73e63f99af6aaa87554567356e82e20f4092400073b5a21332",
            "references/attribution.md references/bi_engine.md references/capacity_planning_editions.md "
            "references/materialized_views.md references/search_indexes.md references/sql_optimization.md "
            "references/storage_billing_models.md references/storage_lifecycle_management.md "
            "references/table_partitioning_clustering.md"),
        ("skills/cloud/bigquery-search", "Buscar datos en BigQuery",
            "42ddb45fd70c4ccc61b3a0fc59340f3d74c2b608502dc8420e153ceddcc6d5ca",
            "references/ai_index.md references/ai_index_status.md references/ai_search.md "
            "references/attribution.md"),
        ("skills/cloud/bigquery-troubleshooting", "Resolver fallos en BigQuery",
            "8ee812715fbd0a7e87583a2d229794ea91c749e3a9e4e275f6a8220696a63c0e",
            "references/access_operations_governance.md references/access_triage_iam.md "
            "references/attribution.md references/cost_compute_capacity.md "
            "references/cost_compute_ondemand.md references/cost_storage.md "
            "references/performance_config_changed.md references/performance_resource_contention.md "
            "references/query_plan_execution_graph.md"),
        ("skills/cloud/bigquery-udfs", "Crear funciones en BigQuery",
            "7869bdee48540e96ed1bd7b1433b1d26d1b590f3e12b686756984ef41a68cae8",
            "references/attribution.md references/iam-and-quotas.md references/python-udfs.md "
            "references/remote-functions.md references/sql-and-js-udfs.md"),
        ("skills/cloud/cloud-build-basics", "Automatizar compilaciones",
            "e05b2a4c7bd2cec7204b93b4dc10d3c61bf3bc05cb34370c252509fc885773e7",
            "references/attribution.md references/cb-create-trigger.md references/cb-list-build-zero-state.md "
            "references/cb-run-trigger.md"),
        ("skills/cloud/cloud-logging-configuration-basics", "Configurar registros",
            "cd4aaedadc85cddbde04c5ac7214d5b3dfa2856cb89bd44f02f3bf7947069655",
            "references/attribution.md"),
        ("skills/cloud/cloud-logging-cross-project-configuration", "Centralizar registros de proyectos",
            "1644a05ec44c9160dab81d83a8393869bdd4f8d33cca59daa227902c4b0e82b0",
            "references/attribution.md"),
        ("skills/cloud/cloud-logging-query-generation", "Escribir consultas de registros",
            "f2f93bb8264439fab09351363bc84e88c0fe02b649457fee8a5c41c63e8cd8cc",
            "references/api_reference.md references/attribution.md references/query_app_engine.md "
            "references/query_audit_logs.md references/query_bigquery.md references/query_cloud_functions.md "
            "references/query_cloud_observability.md references/query_cloud_run.md "
            "references/query_cloud_source_repositories.md references/query_cloud_sql.md "
            "references/query_cloud_storage.md references/query_cloud_tasks.md "
            "references/query_compute_engine.md references/query_dataflow.md references/query_dataproc.md "
            "references/query_deployment_manager.md references/query_gke.md references/query_iam.md "
            "references/query_networking.md references/query_security.md references/query_service_usage.md "
            "references/query_spanner.md references/query_third_party.md"),
        ("skills/cloud/cloud-monitoring-list-time-series-request", "Consultar series temporales",
            "58ca4f8e64ac9b754d2b459a0f7ebcd42562cee565688453b225f27b0c943458",
            "references/attribution.md references/basic_aggregations.md"),
        ("skills/cloud/cloud-monitoring-metric-selection", "Elegir métricas de Monitoring",
            "3325cdb149e4e6ff7ed0fa5706f49a071d3669338b99ac02b6ef192b49ef56c8",
            "references/attribution.md"),
        ("skills/cloud/cloud-network-insights", "Analizar redes",
            "5dd7e818a5068006925da1fe66bd4742f3f5cc0b0305648b30e4ca53a9387f96",
            "references/alerts-logs-metrics.md references/attribution.md "
            "references/monitoring-point-deployment.md references/monitoring-policies.md"),
        ("skills/cloud/cloud-operator", "Operar recursos en la nube",
            "e7bb81673db94af7eadd866dfee6b0cbf0af3b90ce23e3a2a9c5f68074a2fe22",
            "references/attribution.md"),
        ("skills/cloud/cloud-operator-admin-setup", "Administrar Cloud Operator",
            "ab8784695add976dec810934ff158c6575f0b8afd1ca0dac16714e490f793157",
            "references/attribution.md"),
        ("skills/cloud/cloud-operator-setup", "Preparar Cloud Operator",
            "5c0687bbd5e622044b4986fb387c786f440dec3d8586304dc5a14a668465f6ac",
            "references/attribution.md"),
        ("skills/cloud/cloud-operator-share-context", "Compartir contexto de Cloud Operator",
            "aa8facf6064106f061de5a94f86c486e32cd06b9a313566c3463d6956785a497",
            "references/attribution.md"),
        ("skills/cloud/cloud-run-alert-configuration", "Alertas de Cloud Run",
            "cb77c821a3a1b1434fc8904cc0db20c2b728012e6989a078effa6bd1e8bec675",
            "references/attribution.md references/jobs.md references/services.md references/worker_pools.md"),
        ("skills/cloud/cloud-run-basics", "Desplegar en Cloud Run",
            "54a15e02a2cb4efc2b36666bb3950cff2dbb5bc43ec26cfa67c8ccd4c80ac3d9",
            "references/attribution.md references/cli-usage.md references/client-library-usage.md "
            "references/core-concepts.md references/iac-usage.md references/iam-security.md "
            "references/mcp-usage.md references/networking.md"),
        ("skills/cloud/cloud-sql-basics", "Empezar con Cloud SQL",
            "e5ac8badf88c4c136c6cd772362a1bcce65f9dd07648cf4d0b97c5e9801b3546",
            "references/attribution.md references/cli-usage.md references/client-library-usage.md "
            "references/core-concepts.md references/dr-backups.md references/iac-usage.md "
            "references/iam-security.md references/mcp-usage.md"),
        ("skills/cloud/compute-future-reservations", "Reservar capacidad futura",
            "2e24d39d72c522107b999a2f43a70082df4a3801d8cde1337776a18ad7b2fe71",
            "references/attribution.md"),
        ("skills/cloud/compute-host-events-troubleshooting", "Investigar eventos del host",
            "c1e15a659e027af0d047374acb2baaf7492ffb36f6e362ba9801bfb6f7763803",
            "references/attribution.md"),
        ("skills/cloud/compute-log-troubleshooting", "Diagnosticar máquinas por registros",
            "b1d64594d12740500927d98849371bdfe47b62f99bfd78f5ba39714fab2b4756",
            "references/attribution.md references/boot-ssh-firewall.md references/disk-full-resize.md "
            "references/iam-oauth-ops-agent.md references/oom-memory.md"),
        ("skills/cloud/compute-mig-autoscaling-troubleshooting", "Revisar escalado de grupos",
            "c09355affae21bd6c6975199973eaf3115b6248fb2d8004693be75215a2299ca",
            "references/attribution.md"),
        ("skills/cloud/compute-mig-healthcheck-troubleshooting", "Revisar estado de grupos",
            "bfc621e9576cd483314597e563bcaa7f952c8adab910a0136872bc58e29b325e",
            "references/attribution.md"),
        ("skills/cloud/compute-on-demand-reservations", "Reservar capacidad bajo demanda",
            "afb300efab3e172e1dfda6386f86ea7230614d1388b42f21e7cc67452b24b445",
            "references/attribution.md"),
        ("skills/cloud/compute-resource-availability-troubleshooting", "Diagnosticar falta de capacidad",
            "29d73e67d2325ce4d20e0e47d62d25054b8f531023d12f4058c03787df77bdb9",
            "references/attribution.md"),
        ("skills/cloud/compute-spot-capacity-advice", "Planificar capacidad Spot",
            "404f894b03101a2502aa7b143361e5ec794d8e0925530c605889b5b542663be8",
            "references/attribution.md"),
        ("skills/cloud/compute-vm-creation", "Crear máquinas virtuales",
            "503245780ccd2e7091a3c700eb5f4693c8bdf23a934d977bbe66edee051b4969",
            "references/attribution.md references/templates.md"),
        ("skills/cloud/datalineage-bigquery-asset-impact-analysis", "Evaluar el impacto de cambios en BigQuery",
            "f0b94574bfa77246e7857509789121ee966d0a4a369b5aa7b93144e6dfff3dfc",
            "references/attribution.md references/mcp-usage.md"),
        ("skills/cloud/datalineage-summary", "Resumir el linaje de datos",
            "43fa0e62c45ceb50aac34b647666ed612679c3064c96635bb760e29d6eba51ae",
            "references/attribution.md references/mcp-usage.md"),
        ("skills/cloud/detection-engineering-coverage-evaluation", "Evaluar cobertura de detección",
            "cac6316711c336a35ade6272a4ff3f1c33c368835fe0fbfb8c77f1e16b417568",
            "references/attribution.md"),
        ("skills/cloud/developer-device-platform-basics", "Preparar pruebas de dispositivos",
            "dd9bcde3de6296328ba841f36edde0aaa3ffab1facb3bcf90daa73cb1f4f15fe",
            "references/attribution.md"),
        ("skills/cloud/developer-device-platform-device-run", "Ejecutar pruebas en dispositivos",
            "31b23561b5df3b79370c5c4790f26ab2d2cb318071eb6d227c4f93823abf2175",
            "references/android_executable.md references/attribution.md references/device_selection.md "
            "references/instrumentation.md references/multi_config_runs.md references/results.md "
            "references/session_lifecycle.md references/troubleshooting.md"),
        ("skills/cloud/developing-genkit-dart", "Usar Genkit con Dart",
            "f9a65af240d4448458e12996bc196498ab46b125eceba532b0759d8d49376124",
            "references/a2ui.md references/agents-artifacts.md references/agents-background.md "
            "references/agents-branching.md references/agents-custom.md references/agents-deployment.md "
            "references/agents-human-in-the-loop.md references/agents-multi-agent.md "
            "references/agents-sessions.md references/agents-state.md references/agents.md "
            "references/dotprompt.md references/genkit.md references/genkit_anthropic.md "
            "references/genkit_chrome.md references/genkit_firebase_ai.md references/genkit_google_genai.md "
            "references/genkit_mcp.md references/genkit_middleware.md references/genkit_openai.md "
            "references/genkit_shelf.md references/genkit_vertexai.md references/schemantic.md"),
        ("skills/cloud/developing-genkit-go", "Usar Genkit con Go",
            "bcaf7d00e9cbb950cfda77db4d2d9a94c5226b773984059784717f409a4f5032",
            "references/a2ui.md references/agents-artifacts.md references/agents-background.md "
            "references/agents-branching.md references/agents-custom.md references/agents-deployment.md "
            "references/agents-human-in-the-loop.md references/agents-multi-agent.md "
            "references/agents-sessions.md references/agents-state.md references/agents.md "
            "references/flows-and-http.md references/generation.md references/getting-started.md "
            "references/middleware.md references/observability.md references/prompts.md "
            "references/providers.md references/tools.md"),
        ("skills/cloud/developing-genkit-js", "Usar Genkit con JavaScript",
            "73ddb59dbde3659db1f59020838b598b831cb4fda62e2b194c43af089f3ad39b",
            "references/a2ui.md references/agents-artifacts.md references/agents-background.md "
            "references/agents-branching.md references/agents-custom.md references/agents-deployment.md "
            "references/agents-human-in-the-loop.md references/agents-multi-agent.md "
            "references/agents-sessions.md references/agents-state.md references/agents.md "
            "references/best-practices.md references/common-errors.md references/docs-and-cli.md "
            "references/dotprompt.md references/examples.md references/middleware-custom.md "
            "references/middleware.md references/observability.md references/setup.md"),
        ("skills/cloud/gcloud", "Usar la CLI de Google Cloud",
            "21df43002f39ffe041a079729cd8e9326bf841f38ae51b857b3ea3f7db8302cf",
            "references/attribution.md references/cli-usage.md references/mcp-usage.md"),
        ("skills/cloud/gemini-agents-api", "Integrar Gemini Agents",
            "333bf525478c76d50903883c8898ff9427e9b9f06f8f24394acb0df5e05f9cf2",
            "references/attribution.md"),
        ("skills/cloud/gemini-api", "Integrar la API de Gemini",
            "a7dd0a52d35b614534e1747f477770135f8fbe51ea6fc065e1d2158691ffbe1a",
            "references/advanced_features.md references/attribution.md references/bounding_box.md "
            "references/embeddings.md references/live_api.md references/media_generation.md "
            "references/model_tuning.md references/safety.md references/sdks.md "
            "references/structured_and_tools.md references/text_and_multimodal.md"),
        ("skills/cloud/gemini-interactions-api", "Integrar Gemini Interactions",
            "20cca47d6d0c3e9a3f43721449fd4c71b6908b0860a6e1db6a10de993938eff8",
            "references/attribution.md references/data_model.md references/orchestration_and_long_decode.md "
            "references/rest_api.md references/typescript.md"),
        ("skills/cloud/gke-ai-troubleshooting-handle-disruption-gpu-tpu", "Resolver interrupciones de GPU o TPU",
            "9b6465701ed1bfca8eafda544c393bba734627f342ed75ef65e71cca1c10e19d",
            "references/attribution.md"),
        ("skills/cloud/gke-ai-troubleshooting-node-unresponsive-timeout", "Revisar nodos sin respuesta",
            "210171a83dc93a3eb062c83697e055337f4c7154451f77f1462d795aa084d772",
            "references/attribution.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-mxla-hang", "Resolver bloqueos de MXLA",
            "2d58d750a824acaf1e2463557238cd6b2a2a67a9d6c07b88ef0b008fd71e4dee",
            "references/attribution.md references/path-a-compiler-hlo-divergence.md "
            "references/path-b-program-queueing-input-stall.md references/path-c-hardware-network-faults.md "
            "references/path-d-no-detected-or-unknown.md references/path-e-healthy-telemetry.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-partition-overlap", "Revisar particiones de TPU",
            "c15355a0628a9e8fd39d4a94b03d8ad51494c31ccee3c86ede5b821e652b3f24",
            "references/attribution.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-performance-degradation", "Diagnosticar rendimiento de TPU",
            "3834c0886d1ed8e4ace1811649f30b9ba58e1518d4a24e570cacb5ddf8326fe9",
            "references/attribution.md references/path-a-workload-bottlenecks.md "
            "references/path-b-infrastructure-throttling.md references/path-c-no-detected-analyzer.md "
            "references/path-d-healthy-telemetry.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-reservation-stockout", "Revisar reservas de TPU",
            "26f9fe0bea5e69999c7bea2a771492552f23a95c16db2794d9f06e27d3fdbc1a",
            "references/attribution.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-slice-mig-stuck-updating", "Desbloquear actualizaciones de TPU",
            "2f82d14d024fcfefd9e4f2b095560b59f4621ca203328e171777bac2905ec1a5",
            "references/attribution.md"),
        ("skills/cloud/gke-ai-troubleshooting-tpu-vm-repair-stuck", "Revisar reparaciones de TPU",
            "12293b6ad23d752f5904590b6b05cb79fe53b0e05867a85ece48f9fa34fd4604",
            "references/attribution.md"),
        ("skills/cloud/gke-backup-dr", "Copias y recuperación en GKE",
            "839849266fe524952cbb0ad6acd72adac3bb5001aa8b6ee04965e84bffc5e03e",
            "references/attribution.md"),
        ("skills/cloud/gke-basics", "Empezar con GKE",
            "2405af95f516bdd49f3b95eb1eaab0b5e92fa035954708a7320591a9ac10425b",
            "references/attribution.md references/cli-reference.md references/client-library-usage.md "
            "references/core-concepts.md references/iac-usage.md references/mcp-usage.md"),
        ("skills/cloud/gke-batch-hpc", "Cómputo por lotes en GKE",
            "e805ad6bdbe55bf2e91cac2f6b2def19fa1205ca5fc3c83ad66f78f8bfad7263",
            "references/attribution.md"),
        ("skills/cloud/gke-capacity-triage", "Diagnosticar capacidad de GKE",
            "a40fb248f71b9cd991dd5726f67d61d227be7c91c911981496d0a0c2cc497f24",
            "references/accelerators-and-reservations.md references/attribution.md "
            "references/cause-classification.md references/change-proposal.md references/fallback-patterns.md"),
        ("skills/cloud/gke-cluster-creation", "Crear clústeres de GKE",
            "60e8a8d1f8673bfe1c2c30d74581b0ce3bc5450deb0347f063fd2e97c4a7fc80",
            "references/attribution.md"),
        ("skills/cloud/gke-cost-analysis", "Analizar costes de GKE",
            "635dbc5dcd130b4468e737d1f89acacddec805c0c532330d104bfd1dee61d15e",
            "references/attribution.md references/billing-queries.md"),
        ("skills/cloud/gke-custom-golden-image-discovery", "Buscar imágenes base de GKE",
            "1e4ad4c63616ccc0f850b01c9fbc56229dd2207a07a5665532085397b17364f8",
            "references/attribution.md"),
        ("skills/cloud/gke-inference", "Ejecutar inferencias en GKE",
            "06931fb95c68493a5a18f6857bb86d992ed9b885a88c7ece6734ff235e31f731",
            "references/attribution.md"),
        ("skills/cloud/gke-manifest-generation", "Generar manifiestos de GKE",
            "1126ae5778af195a68d557c19dc6ad78b76050cd6081cb2d3d25c9f6afe9bed1",
            "references/ai-inference.md references/attribution.md references/basic-workload.md "
            "references/gateway-api.md references/network-policy.md"),
        ("skills/cloud/gke-multitenancy", "Compartir clústeres de GKE",
            "626c5a094359e97b4f61dae72e3013fff633d0a0bd2345c2f155caa6dc37bbd1",
            "references/attribution.md"),
        ("skills/cloud/gke-networking", "Configurar redes en GKE",
            "1d8e5a48667667f33813e0771875b2dd1ea7c33ed26a3216f3cf254e29a8a5fb",
            "references/attribution.md"),
        ("skills/cloud/gke-node-notready", "Diagnosticar nodos no disponibles",
            "8190f786a5544850a6a37490fb7456c7a267a6177882755d1fc7f47474878faa",
            "references/attribution.md"),
        ("skills/cloud/gke-observability", "Observar GKE",
            "4113b2d6a9cfe62a4ec62f32d2590dd516f8b0bca67edc3d5e3dd66ed7361c56",
            "references/attribution.md references/cluster-node-pod-health-and-gmp.md "
            "references/control-plane-metrics-and-storage.md references/logging-audit-and-apiserver-traces.md"),
        ("skills/cloud/gke-platform-security", "Proteger la plataforma GKE",
            "f249e8bff4cb361b96bc6740c3d4ea31f39dd181b3784eb1dc009eb0cda11ae2",
            "references/attribution.md"),
        ("skills/cloud/gke-productionize", "Preparar GKE para producción",
            "7d52d1b4eed8ccb9ffab8a857deec094b30008f3d12b36d8eb5c5e803c09cfb6",
            "references/attribution.md"),
        ("skills/cloud/gke-reliability", "Mejorar fiabilidad de GKE",
            "c3b86699047f8b8812370c73c5569974f57d096cb3f4e48e3cd37b45b6293ffa",
            "references/attribution.md"),
        ("skills/cloud/gke-statefulset-without-probes", "Revisar sondas de StatefulSet",
            "2f3673d3d0225f17edaac24b579707a939b9dd55f1cd79ad9fcd04d56d8e1909",
            "references/attribution.md"),
        ("skills/cloud/gke-storage", "Almacenar datos en GKE",
            "292b4c05e700ec85daaa37ed8764402842c699d22c6bcf7bab4169cf90bab331",
            "references/attribution.md"),
        ("skills/cloud/gke-storage-troubleshooting", "Resolver fallos de almacenamiento",
            "1e647b8c7dde0d0c11f0adfee961f37c22a8221db9397b1e0062957afeff9993",
            "references/attribution.md"),
        ("skills/cloud/gke-unprotected-statefulset", "Revisar protección de StatefulSet",
            "1a76a88b2ccde18fe3fd67bb796e21a29bc6cfab70e9a35522b46885884231fa",
            "references/attribution.md"),
        ("skills/cloud/gke-upgrades", "Actualizar GKE",
            "16f059b29e19266447bcda5081fb95fdfaa89c45303f0f3abc58f6310cc71429",
            "references/attribution.md references/checklists.md references/runbook-template.md "
            "references/troubleshooting.md"),
        ("skills/cloud/gke-workload-identity", "Configurar identidad de cargas",
            "8e27a92ed883598977bef880185b34ad8c0b4c32e2c28c069bf8331a8984f6c9",
            "references/attribution.md"),
        ("skills/cloud/gke-workload-scaling-troubleshooting", "Diagnosticar escalado de cargas",
            "f8e505963adc661a99f1d7bfdc0d8fd964ae5f0fb1d4404db5b62b2403297a79",
            "references/attribution.md"),
        ("skills/cloud/gke-workload-troubleshooting", "Diagnosticar cargas de trabajo",
            "b3c698a2e30281137ee9e6330063357c4550b45ca0a180c00309f31b2cb59182",
            "references/attribution.md"),
        ("skills/cloud/google-agents-cli-onboarding", "Preparar Google Agents CLI",
            "3213a76a7442544adc97945463c928e0b7c03ccd7e78c8b16cc8f4ae7c1e14a3",
            "references/attribution.md"),
        ("skills/cloud/google-cicd-terraform", "Automatizar entregas con Terraform",
            "65583d024352d6e6b976d8f5e90fa772f12fef3ac404778b52941eb5cbcacf01",
            "references/attribution.md references/gcp-networking-patterns.md references/iam-and-security.md "
            "references/naming-conventions.md references/style-and-structure.md "
            "references/testing-and-mocking.md references/troubleshooting-gcp.md"),
        ("skills/cloud/google-cloud-filestore-autoscale", "Escalar Filestore",
            "96bc595cdec7978ee5c8dba98279b7e35ab3b162887fcff377ee60da16eb0a61",
            "references/attribution.md references/instance-tiers-specs.md references/monitoring-metrics.md "
            "references/troubleshooting-errors.md"),
        ("skills/cloud/google-cloud-global-frontend-configuration", "Configurar un frontend global",
            "5b24273717ecd63bed386b102f60f965d86b55e1bdccd2170bb32d54351e69c9",
            "references/attribution.md references/drift-detection.md references/gcloud-generation.md "
            "references/managed-deployment.md references/resource-discovery.md "
            "references/terraform-generation.md references/terraform-module.md"),
        ("skills/cloud/google-cloud-networking-observability", "Observar redes",
            "a009c7956158e0828d9ec12312449686af9d5332727f11571ae3cad03fe7e068",
            "references/attribution.md references/cloud-armor-analysis.md "
            "references/cloud-cdn-and-certificates-analysis.md references/cloud-dns-analysis.md "
            "references/cloud-nat-analysis.md references/connectivity-tests.md "
            "references/firewall-analysis.md references/load-balancing-analysis.md references/mcp-usage.md "
            "references/metrics-analysis.md references/ncc-analysis.md references/ngfw-policy-analysis.md "
            "references/psc-analysis.md references/secure-web-proxy-analysis.md references/threat-analysis.md "
            "references/vpc-flow-analysis.md references/vpc-flow-logs-cost-estimation.md "
            "references/vpc-routing-and-peering-analysis.md references/vpn-and-router-analysis.md"),
        ("skills/cloud/google-cloud-recipe-auth", "Configurar autenticación",
            "ef1f3fb0ebb8dd24b11b3507497fb054f590b9539111a48cdc0c186680c7c9a6",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-recipe-foundation-builder", "Preparar la infraestructura base",
            "e3855b905567b3a09de38fb48d3be236b3d4770a98e9bc24de5a09f7f94b6ebe",
            "references/admin-iam.md references/attribution.md references/logging-monitoring.md "
            "references/org-policies.md"),
        ("skills/cloud/google-cloud-recipe-onboarding", "Empezar con Google Cloud",
            "e2036b716107220a3ef8bb4f5b084c4e52d10e52cb77add4cc900a606a57b798",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-scc-query", "Consultar Security Command Center",
            "c2e2fec45a8364719e56ec64ec0852f752338727efff52bef30e06f6d00e48d5",
            "references/attribution.md references/finding_schema.md"),
        ("skills/cloud/google-cloud-scc-remediation", "Corregir hallazgos de SCC",
            "ae003c393aa99eb21cbb2448f826953bebfcd337aea5e35457a8b89352be65a5",
            "references/attribution.md references/remediation_iam.md references/remediation_misconfig.md "
            "references/remediation_vuln.md"),
        ("skills/cloud/google-cloud-slo-alert-configuration", "Configurar alertas de objetivos de servicio",
            "1fa1fe431ae84508beeee67c146525604c58181076ca0cbc379152cf4aec1c5a",
            "references/app_hub_labels.md references/attribution.md references/promql_templates.md "
            "references/service_metrics.md"),
        ("skills/cloud/google-cloud-solution-agentic-ai-bidirectional-streaming", "Transmisión bidireccional con agentes",
            "24b748d6998ef3f573eefa8ca3da0cf4e21d23ff66af58b21e27f4965d001eef",
            "assets/output-template.md references/attribution.md references/design-recommendations.md "
            "references/product-mapping.md"),
        ("skills/cloud/google-cloud-solution-agentic-ai-borderless-data-lakehouse", "Integrar agentes y lagos de datos",
            "326a817065cb1a488df4fd231445e8cc59e1ef9815e6553620b71480e62aef21",
            "assets/output-template.md references/attribution.md references/design_recommendations.md "
            "references/product_mapping.md references/product_renaming.md"),
        ("skills/cloud/google-cloud-solution-agentic-ai-data-science-workflow", "Flujos de ciencia de datos",
            "77397d059a931adcf3f07db04a930bfcffb762d849be6a5577d85b21d058691b"),
        ("skills/cloud/google-cloud-solution-agentic-analytics-spark-knowledge-catalog", "Integrar Spark con el catálogo de datos",
            "ae0b3d89806e0532b3bc58bfeebc6c192271f9c12d7709254dc5a3ee7f0d3431",
            "assets/output-template.md references/attribution.md references/design-recommendations.md "
            "references/knowledge-catalog-documentation.md references/product-selection-guidance.md"),
        ("skills/cloud/google-cloud-solution-architecture", "Diseñar soluciones en la nube",
            "5e2b7f3f1652d75f4a33261bc526cded5cd00369142ccac209ebd94b31445db4",
            "assets/output-template.md references/architecture-guides.md references/attribution.md "
            "references/best-practices-guides.md references/decision-making-guides.md"),
        ("skills/cloud/google-cloud-solution-build-deploy-agents", "Crear y desplegar agentes",
            "1194356a38d81f31e8ab7f538d260293650ee23662728f8306b4915e4688f167",
            "assets/implementation-template.md assets/solution-template.md assets/validation-template.md "
            "references/attribution.md references/design-principles.md references/product-mappings.md "
            "references/related-guidance.md"),
        ("skills/cloud/google-cloud-solution-event-driven-decoupling", "Desacoplar servicios mediante eventos",
            "4dc6801660f0dae912359853d4455789698752df26add82804e305a8e4e7aff2",
            "references/attribution.md references/phase1-coupling-assessment.md "
            "references/phase1-outbox-and-bulkheads-go.md references/phase2-pubsub-topology-and-sizing.md "
            "references/phase3-consumer-and-autoscaling.md references/phase4-distributed-tracing.md "
            "references/solution-checklist.md"),
        ("skills/cloud/google-cloud-solution-hybrid-search-alloydb", "Búsqueda híbrida en AlloyDB",
            "94f02b1e06e469c71bff67239be1691e87998c76d83d650dfbe08247c0651b5a",
            "assets/output-template.md references/attribution.md references/design-recommendations.md "
            "references/product-mapping.md references/related-guidance.md"),
        ("skills/cloud/google-cloud-solution-rag-enterprise-search-gke-sqldb", "Búsqueda empresarial con RAG y GKE",
            "f28b721f97a1c1d8b9979b362b667991d56d067559bc3b8dd8a7245a3b33a8c1",
            "assets/output-template.md references/attribution.md references/design-recommendations.md "
            "references/product-selection-recommendations.md references/related-documentation.md"),
        ("skills/cloud/google-cloud-storage-basics", "Empezar con Cloud Storage",
            "b1a00347c118803d3a968c3882e25217daf40986970c6be61893444dd976dfa1",
            "references/cli-api-usage.md references/client-library-usage.md references/core-concepts.md "
            "references/data-management.md references/data-transfer.md references/gcsfuse.md "
            "references/high-performance-storage.md references/iac-usage.md references/mcp-usage.md "
            "references/storage-intelligence.md"),
        ("skills/cloud/google-cloud-storage-bucket-architect", "Diseñar buckets",
            "0c457eddac864fb0113540471d311cca5a86177603e0d8edb2869a8d5b095f34",
            "references/archiving_compliance.md references/backup_dr.md references/gcloud.md "
            "references/log_storage.md references/media_hosting.md references/phase_draft_plan.md "
            "references/phase_output.md references/phase_project_checks.md references/rest.md "
            "references/sdk.md references/sdk_cpp.md references/sdk_go.md references/sdk_java.md "
            "references/sdk_python.md references/sensitive_data.md references/static_website.md "
            "references/storage_for_ai.md references/terraform.md references/ugc_ingestion.md"),
        ("skills/cloud/google-cloud-storage-diagnostic", "Diagnosticar Cloud Storage",
            "399486b29a13d3888725a26a0837a7a09f730a7a4c635dff80fe0d6ebb07ea8d",
            "references/403_troubleshooting.md"),
        ("skills/cloud/google-cloud-storage-fuse", "Montar Cloud Storage con FUSE",
            "b9f55385b77fe6df7cf2ef9ead9854cbab8f48fc84969d9ed55be2a01c352873",
            "references/checkpoint-safety.md references/gke-training-deployment.md "
            "references/performance-diagnosis.md"),
        ("skills/cloud/google-cloud-waf-cost-optimization", "Optimizar costes de arquitectura",
            "e031dc9ef9cf96934af10e2977f47515321c04d711280b2d8ad5a3dc22d618fd",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-waf-operational-excellence", "Evaluar operaciones",
            "12b881bb42bfe2a57af91f2894407f23586fbc62a7094194f11452718a185301",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-waf-performance-optimization", "Optimizar rendimiento",
            "602f6e0edd9ca19e8df438e3c33bd585e522392047f3952fdd99a520ae7ea845",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-waf-reliability", "Evaluar fiabilidad",
            "60ffb279844e9e02a0a8eb5893189859f4510abb95460a784d2fc41c75d7a54d",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-waf-security", "Evaluar seguridad de arquitectura",
            "5d8f0248ff6aa3f1f05c5471693a50276357a7fce6483e34405063360267e6d2",
            "references/attribution.md"),
        ("skills/cloud/google-cloud-waf-sustainability", "Evaluar sostenibilidad",
            "6466fc4b26d9a9b04c6605bee5bbfd4cd2767e85b95839274a28e9b390fc3049",
            "references/attribution.md"),
        ("skills/cloud/graph-flow-gnn", "Redes neuronales de grafos",
            "d0411da9d0652bec56a35bb177ac0f93d550e8c90fdd413bccbdd8e29d1325f5",
            "references/attribution.md references/cloud_graphs.md references/script_template.md"),
        ("skills/cloud/iam-helper-for-policy-management", "Gestionar políticas IAM",
            "b69c033f30338db3ed8d88a8190534bcb392400bce09c5b5051f957146e535fd",
            "references/attribution.md references/v1-allow-policies.md references/v2-deny-policies.md"),
        ("skills/cloud/iap-agent-platform-troubleshooting", "Diagnosticar IAP de Agent Platform",
            "d1040f19e9855e0e21fe2bdba296bd484f43064849f49e41194874f01b278f0d",
            "references/agent-registry.md references/attribution.md references/audit-logs.md "
            "references/cel-attributes.md references/gateway-setup.md references/policy-model.md "
            "references/prerequisites.md references/remediation-access-policies.md "
            "references/remediation-gateway.md references/remediation-registry.md "
            "references/remediation-setup.md references/topology-agent-gateway.md"),
        ("skills/cloud/integration-connectors-network-troubleshooting", "Resolver problemas de red de conectores",
            "698edc5b7612734e99f455b24ae892e9bcd964d4875f99a2b0fca203d073b655",
            "references/architecture-patterns-and-remediation.md references/attribution.md "
            "references/connectivity-tests-and-dns.md"),
        ("skills/cloud/integration-connectors-troubleshooting", "Diagnosticar conectores",
            "65e9d065445243c5e08ccd5a313fe6d41e490ea74b9cbe7e8c396fa53c475681",
            "references/attribution.md references/auth-and-iam.md references/scaling-logging-and-billing.md "
            "references/schema-and-eventing.md"),
        ("skills/cloud/managed-airflow-dag-authoring", "Crear flujos de Airflow",
            "4816692a7e0e253846b909f850e6145c4b0c6696c9d7e13eaa55cdb56531604c",
            "references/attribution.md"),
        ("skills/cloud/managed-airflow-dag-troubleshooting", "Diagnosticar flujos de Airflow",
            "680cad3d85a888492f33020c792ac26ad3427b5064bca61e3dcd2cfa1d7c4d3f",
            "references/attribution.md"),
        ("skills/cloud/managed-airflow-migrations", "Migrar Airflow",
            "f903fe6d71d19ab8f9081de53f864274b1328630a9fd64e1ac9cc54e18f4a50c",
            "references/airflow-3.md references/attribution.md references/environment-inspection.md "
            "references/local-development-environment.md"),
        ("skills/cloud/mldiagnostics-mlrun-discovery", "Localizar ejecuciones de aprendizaje automático",
            "04f4c933bd527daa3950cdc0efdc3b1092568158cd1d436dd5b5b0d3aa604f53",
            "references/attribution.md references/filter-syntax.md references/workload-mapping.md"),
        ("skills/cloud/mldiagnostics-profile-capture", "Capturar perfiles de rendimiento",
            "88a85c7b3cafaec0de873b762a2057b3b664726440c781de736b5577d1bd5562",
            "references/attribution.md references/capture-troubleshooting.md references/tracer-levels.md"),
        ("skills/cloud/mldiagnostics-run-analysis", "Analizar ejecuciones de modelos",
            "948657eb93aab942ae696caf9a6a25a79a5d3942fe945fef4745ef910e507fbd",
            "references/attribution.md references/on-demand-analysis-and-events.md "
            "references/profile-analysis-and-routing.md"),
        ("skills/cloud/secops-cases", "Gestionar casos de SecOps",
            "cbf1f4bbe8b3d0674efabfab1f9a3e1196fc47c249fb37d12b11c20f305e37f1",
            "references/attribution.md"),
        ("skills/cloud/secops-hunt", "Análisis defensivo de eventos",
            "b4b316858716e8b291ddc6715436231642b7e93fb646625f06af39fc361410f6",
            "references/01_nation_state_apt_espionage.md references/02_ransomware_and_ecrime_operations.md "
            "references/03_edge_appliances_and_zero_day_exploitation.md "
            "references/04_red_team_assessments_lotl_and_soc_ir.md "
            "references/05_ot_ics_and_ai_workload_security.md references/attribution.md"),
        ("skills/cloud/secops-investigate", "Investigar alertas de SecOps",
            "e4eb889cd2838cdca694d2362d4ae3542eb954eaa7753c36efc70f6dd0c8fc64",
            "references/attribution.md"),
        ("skills/cloud/secops-triage", "Clasificar alertas de SecOps",
            "5ed26965548dc5a812498b18f0a1e8da13ba299713230e65784dca3d65e87049",
            "references/01_keycloak_identity.md references/02_gcp_iam_compute_and_keys.md "
            "references/03_kubernetes_and_containers.md "
            "references/04_endpoint_auditd_vss_and_linux_containers.md "
            "references/05_network_dns_webrtc_and_gti.md references/06_mssp_and_cmdb_enrichment.md "
            "references/07_pfsense_firewall_and_wireguard.md "
            "references/08_hybrid_ad_cloud_and_cisa_aa26_237a.md references/attribution.md"),
        ("skills/cloud/servicehealth-incident-correlation", "Correlacionar incidentes de servicio",
            "dbd5057e3885a44a200dc44c17df2aaaa56395c9113c16acc633612607ba16e8",
            "references/attribution.md references/coverage.md references/errors.md "
            "references/report-examples.md references/rest-fallback.md"),
        ("skills/cloud/spanner-basics", "Empezar con Spanner",
            "784785449ec051c751ada195459db55394c7dd9cd2c8ec21d2e120865e0bd22b",
            "references/attribution.md references/cli-usage.md references/client-library-usage.md "
            "references/core-concepts.md references/iam-security.md references/mcp-usage.md "
            "references/postgresql-dialect.md references/queues-usage.md references/schema-design.md "
            "references/terraform-usage.md"),
        ("skills/cloud/spanner-graph-query-tuning", "Optimizar consultas de grafos en Spanner",
            "4b0b9263b39b3aab25b20fb432df64cb9e74aa2b724b0429c6183cde5a568457",
            "references/attribution.md references/gql-rewrite-patterns.md "
            "references/profile-and-hints-guide.md"),
        ("skills/cloud/spanner-graph-schema-best-practices", "Diseñar esquemas de grafos",
            "8e0f8748cb9d247afef1155b9c91ebc916c7236eab21b4e5691546e97944d2e9",
            "references/attribution.md references/edge-traversal-and-indexing.md "
            "references/topology-and-edge-folding.md"),
        ("skills/cloud/spanner-relational-to-graph", "Migrar de tablas a grafos",
            "caf53453909abe5217f0a4a5875c72297f584874cdb27b06544203cf33e78f45",
            "references/attribution.md references/cloud-spanner-guide.md references/gql-cheat-sheet.md "
            "references/patterns.md references/spanner-graph-ddl-syntax.md "
            "references/structural-invariants.md references/synthesized-conversions.md"),
        ("skills/cloud/workload-manager-basics", "Empezar con Workload Manager",
            "e0d9aed07ee8b69a834377edbc2e1dce353a1fa2669c94f610cf1011d2a3443d",
            "references/attribution.md references/client-library-usage.md references/core-concepts.md "
            "references/general-best-practices.md references/iam-security.md references/public-cli-status.md "
            "references/public-mcp-status.md references/rest-usage.md references/setup-prerequisites.md"),
    ),
    "Google Drive": collection(
        "googleworkspace/cli", "a03c82b813732736e64d62910fd98f48b01a40c7",
        ("skills/gws-drive", "Gestionar archivos, carpetas y unidades compartidas",
            "b4e87ae3ba0645defddaa9157758bba336d0df4d6c60f27e420009e1c80b2433"),
        ("skills/gws-drive-upload", "Subir archivos a Google Drive",
            "1a084650095bb03a24bee84bdb0cabca3bd955f8fff8d1556f3540bfe57dc2b5"),
        ("skills/gws-events", "Consultar eventos de Workspace para cambios de Drive",
            "d4b865ecb77977db430988a0d5bf0abce08a1e4621090e75a04adc98734d2458"),
        ("skills/gws-gmail", "Usar Gmail para enviar enlaces de Drive",
            "69cc17e0fa9ac9ec11f33527a543d63b16363936e1159b5319806bf86c9a3397"),
        ("skills/gws-shared", "Comandos y autenticación de Workspace",
            "cf4be4fed5d1a7741186cb564cc9dcd998cf84d2a37c945206ce20ed6fa26bca"),
        ("skills/recipe-bulk-download-folder", "Descargar todos los archivos de una carpeta",
            "3bd01fe1dc47f7e35f0ad57377af5d5e633ad52d79e65a8a7a3ede844e4c5984"),
        ("skills/recipe-create-shared-drive", "Crear una unidad compartida y añadir miembros",
            "74db0d6f9b45b56500bbe0638aae08d28949134b9af414cc577340c315451736"),
        ("skills/recipe-email-drive-link", "Compartir un archivo y enviar el enlace por correo",
            "2d3e07ad9c6279e70a5e3b7fdb97f6712a06de2fe4651ed385710b9696dd644f"),
        ("skills/recipe-organize-drive-folder", "Organizar archivos en carpetas",
            "1b0ff977a1d3b028ffed8ba251592bfa18c523048adeb44d92d41bf46d0cf685"),
        ("skills/recipe-share-folder-with-team", "Compartir una carpeta con el equipo",
            "57cfa7f8bab3822481f6a0b47e6285af76c94e56d82628149ee1037693ae2fd4"),
        ("skills/recipe-watch-drive-changes", "Recibir avisos de cambios en archivos o carpetas",
            "e01cb48522a3246fbbd8ce0f89c14a2f6c734839d38527ebbb26bc798cd2ad23"),
    ),
    "Google Play": collection(
        "android/skills", "c3391a1fd07434c7d4e4b34838cbca26e5f569d0",
        ("play/engage-sdk-integration", "Integrar el SDK de Engage",
            "ca53ff3abc5dc2ff56315242cf8bf1b1834ff7d549d67a1a2090dc92d57fa00c",
            "references/android/guide/playcore/engage/faq.md references/android/guide/playcore/engage/food.md "
            "references/android/guide/playcore/engage/healthandfitness.md "
            "references/android/guide/playcore/engage/listen.md "
            "references/android/guide/playcore/engage/otherverticals.md "
            "references/android/guide/playcore/engage/read.md "
            "references/android/guide/playcore/engage/shopping.md "
            "references/android/guide/playcore/engage/social.md "
            "references/android/guide/playcore/engage/travel.md "
            "references/android/guide/playcore/engage/tv/continue-watching/index.md "
            "references/android/guide/playcore/engage/tv/entitlements.md "
            "references/android/guide/playcore/engage/tv/getting-started.md "
            "references/android/guide/playcore/engage/tv/recommendations.md "
            "references/android/guide/playcore/engage/watch.md references/clusters.md references/common.md "
            "references/patterns.md references/requests.md references/schemas/food.md "
            "references/schemas/listen.md references/schemas/other.md references/schemas/read.md "
            "references/schemas/shopping.md references/schemas/social.md references/schemas/travel.md "
            "references/schemas/tv.md references/schemas/watch.md references/troubleshooting.md"),
        ("play/play-billing-library-version-upgrade", "Actualizar Play Billing",
            "11a420f3eb77b197009a0eacfc511b5598ce02fc727810581f9ebb40397381ea",
            "references/android/google/play/billing/release-notes.md references/migration-logic.md "
            "references/version-checklist.md"),
    ),
    "Infisical": collection(
        "Infisical/ai-skills", "4bd1270d8a57f7433bfdc137b21686a9cccfa1a1",
        ("plugins/infisical-access-control/skills/infisical-access-control", "Control de acceso",
            "8510f0bc128a2b412a5dfb3ac4648fd9ea195db7d98d37a2060e3f4d0e6bb75b",
            "references/approvals-and-audit.md references/roles-and-permissions.md"),
        ("plugins/infisical-agent/skills/infisical-agent", "Configurar Infisical Agent",
            "414b73e87100f962e35239af62c8e20a4876255684856340c047d62a5aae8bf4",
            "references/agent-config.md references/deployment-examples.md references/template-functions.md"),
        ("plugins/infisical-api/skills/infisical-api", "Integrar la API",
            "8ed5c06db6a3513ee260fa208d7cf51b075f19bf80b2c67335fb84d4765714ad",
            "references/authentication.md references/pagination-and-rate-limits.md "
            "references/projects-and-identities.md references/secrets-endpoints.md"),
        ("plugins/infisical-app-connections/skills/infisical-app-connections", "Conectar aplicaciones",
            "9b302bc87ff0e08b9b5e11722dc9970327534b99427b2c277a14222ef0cc0eaf",
            "references/api-surface.md references/cloud-providers.md references/connection-catalog.md "
            "references/credentials-by-connection.md references/databases-and-infra.md "
            "references/git-and-cicd.md"),
        ("plugins/infisical-dynamic-secrets/skills/infisical-dynamic-secrets", "Secretos dinámicos",
            "726050b0f9d9b9c03892a7bf3ced30d90872a9d65e81ec0173f0374e3f5de10a",
            "references/cloud-iam.md references/nosql-and-cache.md references/overview.md "
            "references/sql-databases.md references/ssh-and-kubernetes.md"),
        ("plugins/infisical-gateway/skills/infisical-gateway", "Configurar Gateway",
            "2264fb29c9a422cdf469d284cc0a37477e838cacf2df84b4dbf78c094efd37b6",
            "references/deployment-and-networking.md references/pools-and-consumers.md"),
        ("plugins/infisical-kms/skills/infisical-kms", "Gestionar claves",
            "dfa26ee2babc867b0c67d742f0a449f02c3dd7d0a400b67e239eb1b7fb38b360",
            "references/external-kms-and-kmip.md references/keys-and-operations.md"),
        ("plugins/infisical-kubernetes-operator/skills/infisical-kubernetes-operator", "Operador de Kubernetes",
            "89c09fac8a7b3c55450be13cbd23ca9098528c1cc7d83d3e0ad7be5bda548543",
            "references/dynamic-and-push.md references/install-and-auth.md references/syncing-secrets.md"),
        ("plugins/infisical-pam/skills/infisical-pam", "Accesos privilegiados",
            "dbe0abb9104b5cd642c57070c7dcc3f7b6b60667ebdb8a5d92b91a83a523f573",
            "references/accounts-and-access.md references/sessions-and-agents.md"),
        ("plugins/infisical-pki/skills/infisical-pki", "Gestionar certificados",
            "a85ae8596ee5cea99b9cb1d1a1c9cc6329abd2bf7b59d35d4b3966105f2687db",
            "references/certificate-authorities.md references/code-signing.md "
            "references/issuance-and-enrollment.md references/pki-syncs-and-distribution.md"),
        ("plugins/infisical-secret-rotation/skills/infisical-secret-rotation", "Rotación de secretos",
            "cf451e006c59dd0cbd58f5e73a6287d58b35338dbb2a190e23cae8917c7c8ee0",
            "references/cloud-and-saas.md references/machine-accounts.md references/rotation-overview.md "
            "references/sql-databases.md"),
        ("plugins/infisical-secret-scanning/skills/infisical-secret-scanning", "Detección de secretos expuestos",
            "a8d958b083564774307d145056ebaf4eebcb91c21484c81566f3be4868db6cda",
            "references/cli-and-honey-tokens.md references/scanning-and-findings.md"),
        ("plugins/infisical-secret-syncs/skills/infisical-secret-syncs", "Sincronización de secretos",
            "6b5eaa0067864c59922936140f633847c3aed478fe3be361f9bbf10a241ccad6",
            "references/aws-gcp-azure.md references/github-vercel-cloudflare.md references/sync-overview.md "
            "references/vault-and-others.md"),
        ("plugins/infisical-self-host/skills/infisical-self-host", "Alojamiento propio",
            "5167a29823b4682a121a0d44736b19d5b59470bc06367345d9bb197a57adc15a",
            "references/docker-deployment.md references/environment-variables.md "
            "references/kubernetes-deployment.md references/scaling-and-ha.md"),
        ("plugins/infisical-setup/skills/infisical-setup", "Configuración inicial",
            "73f749ca63324b6d5aa0473e427610ec45c55fc52c16e309a8f65b2377796ad8",
            "references/agent-bootstrap.md references/cicd-integration.md references/cli-setup.md "
            "references/docker-integration.md references/kubernetes-operator.md "
            "references/machine-identity-auth.md references/sdks.md"),
        ("plugins/infisical-sso/skills/infisical-sso", "Inicio de sesión único",
            "e046d5754e21d6ee720b556ed683d800082cc98c2d315a09dc2890eb4dd859d7",
            "references/scim-and-groups.md references/sso-setup.md"),
        ("plugins/infisical-terraform/skills/infisical-terraform", "Integrar Terraform",
            "52da90dc1f7c8ad52be3658f3501a105e629f5558f314972ec11a230829f49ab",
            "references/provider-setup.md references/resources-and-data-sources.md "
            "references/terraform-cloud-oidc.md"),
    ),
    "Netlify": collection(
        "netlify/context-and-tools", "ad0f24fd0e373f67a7db9d28b9dea81c6ca67aa6",
        ("skills/netlify-access-control", "Control de acceso",
            "8a67b25de678aa7e369b105ef0f6c25f01449d2b04e457a8009206e743ad6b11",
            "references/two-layer-pattern.md"),
        ("skills/netlify-agent-runner", "Ejecutar agentes",
            "c5f619d6b1a023c017324e26cf376f9b6906d3f005dbfc13b5f50271ec05af30"),
        ("skills/netlify-ai-gateway", "Configurar AI Gateway",
            "c5a22c2bc88d2bd989596186139d3b006730f58fd70504f9a3ff637c76563fff"),
        ("skills/netlify-blobs", "Almacenar objetos",
            "f87448ce0876c35c01a639de39addbf784d7876747984fe162c3bf8002ddda94"),
        ("skills/netlify-caching", "Configurar caché",
            "9d35515768fae0192d5403af6411bebe583877aa82d099098de3c793716e422e"),
        ("skills/netlify-config", "Configurar un sitio",
            "ec84999f45da93b6bb856d2f058e60c29fd4ac0fb55069063f0d2798b4415ab9"),
        ("skills/netlify-database", "Trabajar con bases de datos",
            "c77715f19d8707c4016c77b73996feaabca118201ea24d9c365e038ecbe01424",
            "references/cli-commands.md references/legacy-extension.md references/local-dev.md "
            "references/migration-from-extension.md references/migrations.md "
            "references/operational-footguns.md"),
        ("skills/netlify-deploy", "Desplegar sitios",
            "5d55b4c77b94058bc7b398814672d56fbe3e142e8b544e23b2a2db30ec61dc4f",
            "references/cli-commands.md references/deployment-patterns.md references/netlify-toml.md"),
        ("skills/netlify-edge-functions", "Crear Edge Functions",
            "aac1d528d58ad072ac420e385319c04f164273c8e73d6f3e05822130f6d49fc1"),
        ("skills/netlify-forms", "Recibir formularios",
            "7c2d8065f07b8218cab28be5559dbfc2dc5c13302e6bcc1d5276390262bd6d05"),
        ("skills/netlify-frameworks", "Configurar frameworks",
            "c923b4b6b6c94eabeb73c8efe9d37a542ad5deaca580f012ecd9c8212badb245",
            "references/astro.md references/nextjs.md references/nuxt.md references/sveltekit.md "
            "references/tanstack.md references/vite.md"),
        ("skills/netlify-functions", "Crear funciones",
            "8123df747928cba8379bbdb0bf9d14b89c4cfcf0d73793999d285ee7eb2b28e7"),
        ("skills/netlify-identity", "Usuarios e identidad",
            "c1b038eb69a4f11e494fd1c10929a836955a499ff606281f244a521330bc021c",
            "references/advanced-patterns.md references/authorization-and-sessions.md"),
        ("skills/netlify-image-cdn", "Optimizar imágenes",
            "1a7a735307c03dd77747d14c1f0fc60b4015df51d1a1d680ea19c0adfc859ec9",
            "references/user-uploads.md"),
        ("skills/netlify-mcp-servers", "Conectar servidores MCP",
            "56ddc865bd521381819217f5d6030fbf5d031646d23ee7491bfb6be88bc36644",
            "references/authentication.md references/connecting-clients.md references/file-uploads.md"),
        ("skills/netlify-server", "Configurar el servidor",
            "fb997beebdbf099249901ed2a071895063de26b8622e37f0610224b43ee87435"),
    ),
    "OCI CLI": collection(
        "oracle/skills", "c49153f27308b7cfafa2eb8c583bf22b18d20b88",
        ("oci/database-cloud-services/basedb", "Base Database mediante OCI API MCP",
            "640e4534bd60862b6095b4ebbe6c42bfc394e0dcfcb77298e50b6fc1e892c8c6",
            "references/oci-api-mcp-server.md references/validation.md"),
        ("oci/enterprise-ai", "Enterprise AI",
            "f8195b60dfcb981961b9ea433c0a94c7b0ddd39b97d36c7a798a5fee6c2f3bfc",
            "agent-workflows/agent-tools.md agent-workflows/hosted-applications.md "
            "agent-workflows/responses-api-agents.md cost/cost-estimation.md data/rag-and-search.md "
            "governance/private-endpoints-and-governance.md integrations/oracle-platform-integrations.md "
            "models/custom-and-imported-models.md models/enterprise-ai-models.md"),
        ("oci/database-cloud-services/exacc", "Exadata Cloud@Customer mediante OCI API MCP",
            "7ec05897f6d39549cf4df3ccf9c94d88dd45bfb47069187ba7d00c09bca23e4f",
            "references/oci-api-mcp-server.md"),
        ("oci/database-cloud-services/exadb-d", "Exadata dedicado mediante OCI API MCP",
            "5033eff63bbaad3c8ac7b51583e70a3f5814ff2df32bec8ccc555205991a3f1c",
            "references/oci-api-mcp-server.md references/secret-handling.md references/validation.md"),
        ("oci/database-cloud-services/exadb-xs", "Exadata a escala mediante OCI API MCP",
            "e8825e96fb116022520e07cb10f0306e7fd47315fad100addb31af193ad2c426",
            "references/oci-api-mcp-server.md references/validation.md"),
        ("oci/functions/oci-functions-troubleshoot", "Diagnosticar OCI Functions",
            "47efd02c97a415463553a30af389ee9f463f5d219d6553e9f9bafe60d9a42535",
            "references/create.md references/deploy.md references/error-patterns.md "
            "references/example-prompts.md references/invoke.md references/observability.md "
            "references/setup-and-runtime.md"),
        ("oci/oke/skills/oke-cluster-generator", "Crear clústeres OKE",
            "a9513a99e2b976ea66a5fa56ef85cc491280ebd5dbfb52694e9328c8bc80508d",
            "output-templates/schema.md output-templates/terraform.md reference.md "
            "references/questionnaire.md"),
        ("oci/oke/skills/oke-gva-deployer", "Desplegar GVA en OKE",
            "f1d2b734aaf424f4b156890d56d42f152651ca2294a3b6263a411a5a876876e5",
            "references/gva.md validation-report-template.md"),
        ("oci/oke/skills/oke-troubleshooter", "Diagnosticar clústeres OKE",
            "ef7b3bf308d35e939cb55783e2b6e05955e1bab64ae7b0e245497bbf03b301e5",
            "evidence-collectors.md final-report-template.md symptom-triage.md"),
    ),
    "Resend": collection(
        "resend/resend-skills", "cf55671722e130d74afe5166d222095007eb02c8",
        ("skills/agent-email-inbox", "Recibir correos en un agente",
            "aa7263e9ab7077920c0c92c26a869344d15aa82c5e8dcf2a9ff8b0a8095ec851",
            "references/advanced-patterns.md references/security-levels.md references/webhook-setup.md"),
        ("skills/email-best-practices", "Mejorar la entrega de correos",
            "4af5befbda985f771625eea391562be2ddc9a998dff3cb7619ab01b381e7e4da",
            "references/accessibility.md references/compliance.md references/deliverability.md "
            "references/email-capture.md references/email-types.md references/list-management.md "
            "references/marketing-emails.md references/sending-reliability.md "
            "references/transactional-email-catalog.md references/transactional-emails.md "
            "references/webhooks-events.md"),
        ("skills/react-email", "Diseñar correos con React",
            "4d9a397854c55476f2a1f8c90c422e8c51c90a77b012d73d4edcc30c58b1871b",
            "references/COMPONENTS.md references/EDITOR.md references/I18N.md references/PATTERNS.md "
            "references/SENDING.md references/STYLING.md"),
        ("skills/resend-cli", "Usar Resend CLI",
            "486b6f089a206260547c593cd628b0b06c639742f0db20811317acf48eef02ad",
            "references/api-keys.md references/auth.md references/automations.md references/broadcasts.md "
            "references/contact-properties.md references/contacts.md references/domains.md "
            "references/emails.md references/error-codes.md references/inboxes.md references/logs.md "
            "references/security-checks.md references/segments.md references/suppressions.md "
            "references/templates.md references/topics.md references/webhooks.md references/workflows.md"),
    ),
    "Sentry": collection(
        "getsentry/cli", "3567c3c937b5cc06667d5b023bda0b2d3f472c54",
        ("packages/cli/plugins/sentry-cli/skills/sentry-cli", "Usar la CLI de Sentry",
            "27d192a23fb515da0401f44a81be0433bd58cd30451ab85bffcd5976a4121ef8",
            "references/agent-conversation.md references/alert.md references/api.md references/auth.md "
            "references/build.md references/cli.md references/code-mappings.md references/dart-symbol-map.md "
            "references/dashboard.md references/debug-files.md references/docs.md references/event.md "
            "references/explore.md references/feedback.md references/info.md references/init.md "
            "references/issue.md references/local.md references/log.md references/monitor.md "
            "references/org.md references/platform.md references/proguard.md references/project.md "
            "references/react-native.md references/release.md references/replay.md references/repo.md "
            "references/schema.md references/snapshots.md references/sourcemap.md references/span.md "
            "references/status.md references/team.md references/trace.md references/trial.md "
            "references/wasm-split.md"),
    ) + collection(
        "getsentry/sentry-for-ai", "8aced4c0c5fd59a92035b0a36e57de75f727b258",
        ("src/skills/sentry-create-alert", "Crear alertas",
            "5c0cf24a10f949ed9259d82aa238030f9f84f3490dbc78907b3a3f87e762dd12"),
        ("src/skills/sentry-otel-exporter-setup", "Exportar datos con OpenTelemetry Collector",
            "5c6a390d2e167f32efe92095f13d47310b749329c1ed23fb43a35c426705e67b"),
        ("src/skills/sentry-snapshots-cocoa", "Configurar Snapshots en Cocoa",
            "48e4aad16c46ecfc0b4544ad3b5c65a6de458a0ab464a2fd24e6f7c6d77a8f8b",
            "references/github-actions-fanout.md references/github-actions-simple.md "
            "references/github-actions-swift-snapshot-testing.md references/snapshot-previews.md "
            "references/snapshots.md references/wizard-setup.md"),
    ),
    "Supabase": collection(
        "supabase/agent-skills", "c9be0e931b7930f7d02126d04774d904c381e7d7",
        ("skills/supabase", "Integrar Supabase",
            "a5f461e428839907c2bf03bb5adfd5f7642ecf2105644ae00b0a90f73e55175b",
            "CHANGELOG.md assets/feedback-issue-template.md references/skill-feedback.md"),
        ("skills/supabase-postgres-best-practices", "Optimizar PostgreSQL",
            "d91704aad316b865a244ff5f1c98d5cec9756eb53d80e2b6c71d8470575224a3",
            "CHANGELOG.md references/_contributing.md references/_sections.md references/_template.md "
            "references/advanced-full-text-search.md references/advanced-jsonb-indexing.md "
            "references/conn-idle-timeout.md references/conn-limits.md references/conn-pooling.md "
            "references/conn-prepared-statements.md references/data-batch-inserts.md "
            "references/data-n-plus-one.md references/data-pagination.md references/data-upsert.md "
            "references/lock-advisory.md references/lock-deadlock-prevention.md "
            "references/lock-short-transactions.md references/lock-skip-locked.md "
            "references/monitor-explain-analyze.md references/monitor-pg-stat-statements.md "
            "references/monitor-vacuum-analyze.md references/query-composite-indexes.md "
            "references/query-covering-indexes.md references/query-index-types.md "
            "references/query-missing-indexes.md references/query-partial-indexes.md "
            "references/schema-constraints.md references/schema-data-types.md "
            "references/schema-foreign-key-indexes.md references/schema-lowercase-identifiers.md "
            "references/schema-partitioning.md references/schema-primary-keys.md "
            "references/security-privileges.md references/security-rls-basics.md "
            "references/security-rls-performance.md"),
    ),
    "Vercel": collection(
        "vercel-labs/agent-skills", "18e8440f8e9eebe072fe1617bf19af957e942a97",
        ("skills/deploy-to-vercel", "Desplegar proyectos y vistas previas",
            "b56c7c3b1dca87f4a4063752071e345dcb1d4e7c7f265c6891aefa806950f352"),
        ("skills/vercel-cli-with-tokens", "Usar Vercel CLI con autenticación",
            "825be41495caa43e7bbd85c82721d8a6292d652c07ff474b853a76066a3982a9"),
        ("skills/web-design-guidelines", "Revisar interfaces web",
            "31367f892daf8ff0601d34f5aa31c01b01a16a364591775e33d4c3342d30b999",
            "references/command.md"),
        ("skills/writing-guidelines", "Revisar textos",
            "03be38c5dcbf98cdbf88a899050fe76d89e36c450a4a0993a72dcbd8f1d8d860"),
    ),
}
