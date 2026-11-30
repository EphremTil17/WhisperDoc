// A shared fake library, not a test: its public class is the point.
// ignore_for_file: avoid-top-level-members-in-tests
import 'dart:io';

import 'package:flutter_client/services/utility/secure_vault_service.dart';
import 'package:mocktail/mocktail.dart';

/// A [SecureVaultService] that keeps credentials in a map, so a test can
/// check what was stored, read it back after a reload, and seed old entries.
class InMemoryVault extends Fake implements SecureVaultService {
  /// The stored credentials, by key.
  final Map<String, String> entries = {};
  int initializeCalls = 0;

  /// The store can't be read, like a locked Credential Manager.
  bool unreadable = false;

  @override
  Future<void> initialize() async => initializeCalls++;

  @override
  Future<void> storeCredential(String key, String value) async =>
      entries[key] = value;

  @override
  Future<String?> retrieveCredential(String key) async =>
      unreadable ? null : entries[key];

  @override
  Future<String?> readCredential(String key) async {
    if (unreadable) throw const FileSystemException('Vault locked');

    return entries[key];
  }

  @override
  Future<void> deleteCredential(String key) async => entries.remove(key);
}
