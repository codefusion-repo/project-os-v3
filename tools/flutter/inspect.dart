// Run with the selected Flutter SDK's package configuration, never the app's.
import 'dart:convert';
import 'dart:io';

import 'package:pub_semver/pub_semver.dart';
import 'package:yaml/yaml.dart';

Map readManifest(String path) {
  final document = loadYaml(File(path).readAsStringSync());
  if (document is! Map) throw const FormatException();
  return document;
}

void compatible(Object? constraint, String version, String name) {
  if (constraint == null) return;
  if (!VersionConstraint.parse(constraint.toString())
      .allows(Version.parse(version))) {
    throw StateError('$name incompatible con el proyecto');
  }
}

void main(List<String> args) {
  try {
    final spec = readManifest('pubspec.yaml');
    final lock = readManifest('pubspec.lock');
    final packages = lock['packages'] as Map;
    final deps = spec['dependencies'] as Map;
    if (deps['flutter']?['sdk'] != 'flutter') {
      throw StateError('Selecciona la raíz de una aplicación Flutter');
    }
    for (final limits in [spec['environment'], lock['sdks']]) {
      compatible(limits['sdk'] ?? limits['dart'], args[0], 'Dart');
      compatible(limits['flutter'], args[1], 'Flutter');
    }
    if (spec.containsKey('dependency_overrides') ||
        spec.containsKey('resolution') ||
        packages.values.any((p) => !['hosted', 'sdk'].contains(p['source']))) {
      throw StateError(
        'Usa una app independiente con dependencias fijadas de pub o del SDK',
      );
    }
    for (final name in deps.keys) {
      final resolved = packages[name];
      if (resolved == null) throw StateError('Dependencias pendientes');
      final constraint = deps[name];
      compatible(
        constraint is Map ? constraint['version'] : constraint,
        resolved['version'],
        name,
      );
    }
    print(
      jsonEncode({
        'flame': deps.containsKey('flame')
            ? packages['flame']['version']
            : null,
      }),
    );
  } on StateError catch (error) {
    stderr.writeln(error.message);
    exitCode = 1;
  } on Object {
    stderr.writeln(
      'Revisa pubspec.yaml, pubspec.lock y las restricciones de versión',
    );
    exitCode = 1;
  }
}
