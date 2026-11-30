import 'package:flutter/foundation.dart';
import 'package:flutter_test/flutter_test.dart';
import 'package:flutter_client/services/utility/logging_service.dart';

void main() {
  group('LogEntry', () {
    test('formatted is local time to the millisecond', () {
      final entry = LogEntry(
        timestamp: DateTime(2026, 1, 10, 14, 30, 45, 7),
        level: 'INFO',
        message: 'Test message',
      );

      expect(entry.formatted, equals('14:30:45.007 | INFO  | Test message'));
    });

    test('a UTC timestamp is shown in local time', () {
      final local = DateTime(2026, 1, 10, 14, 30, 45);
      final entry = LogEntry(
        timestamp: local.toUtc(),
        level: 'INFO',
        message: 'm',
      );

      expect(entry.time, '14:30:45');
    });

    test('level is padded correctly', () {
      final entry = LogEntry(
        timestamp: DateTime(2026, 1, 10, 14, 30, 45),
        level: 'WARN',
        message: 'Warning',
      );

      // WARN should be padded to 5 chars
      expect(entry.formatted, contains('WARN '));
    });
  });

  group('LoggingService Buffer', () {
    test('logs getter returns list of entries', () {
      final service = LoggingService();

      // Clear any existing logs first by creating entries
      // Note: LoggingService is a singleton, so we work with what's there
      final initialCount = service.logs.length;

      service.info('Test log entry');

      expect(service.logs.length, greaterThan(initialCount));
    });

    test('logs list is unmodifiable', () {
      final service = LoggingService();
      final logs = service.logs;

      expect(
        () => (logs as List).add(
          LogEntry(
            timestamp: DateTime.now(),
            level: 'TEST',
            message: 'Should fail',
          ),
        ),
        throwsA(isA<UnsupportedError>()),
      );
    });

    test('different log levels work correctly', () {
      const logLevelCount = 4;
      final service = LoggingService();
      final initialCount = service.logs.length;

      service.info('Info message');
      service.warning('Warning message');
      service.error('Error message');
      service.debug('Debug message');

      expect(service.logs.length, equals(initialCount + logLevelCount));
    });

    test('log entries have correct levels', () {
      final service = LoggingService();

      service.info('Test info');
      final infoEntry = service.logs.last;
      expect(infoEntry.level, equals('INFO'));

      service.warning('Test warning');
      final warnEntry = service.logs.last;
      expect(warnEntry.level, equals('WARN'));

      service.error('Test error');
      final errorEntry = service.logs.last;
      expect(errorEntry.level, equals('ERROR'));

      service.debug('Test debug');
      final debugEntry = service.logs.last;
      expect(debugEntry.level, equals('DEBUG'));
    });

    test('a release build keeps debug lines out of the logs', () async {
      final service = LoggingService();
      service.keepDebug = false;
      addTearDown(() => service.keepDebug = kDebugMode);
      final emitted = <LogEntry>[];
      final sub = service.onLog.listen(emitted.add);
      addTearDown(sub.cancel);
      final before = service.logs.length;

      service.debug('Frame sent');
      service.info('Recording started');
      await Future<void>.delayed(Duration.zero);

      expect(service.logs.length, before + 1);
      expect(service.logs.last.message, 'Recording started');
      expect(emitted.map((e) => e.level), ['INFO']);
    });
  });

  test('clear empties the buffer', () {
    final service = LoggingService()..info('Before clearing');

    service.clear();

    expect(service.logs, isEmpty);
  });

  group('LoggingService Stream', () {
    test('onLog stream emits entries', () async {
      final service = LoggingService();

      // Listen for the next entry
      final future = service.onLog.first;

      service.info('Stream test');

      final entry = await future;
      expect(entry.message, equals('Stream test'));
    });
  });
}
