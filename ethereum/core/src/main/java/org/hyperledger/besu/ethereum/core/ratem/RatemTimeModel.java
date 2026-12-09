/*
 * Copyright contributors to Hyperledger Besu.
 *
 * Licensed under the Apache License, Version 2.0 (the "License"); you may not use this file except in compliance with
 * the License. You may obtain a copy of the License at
 *
 * http://www.apache.org/licenses/LICENSE-2.0
 *
 * Unless required by applicable law or agreed to in writing, software distributed under the License is distributed on
 * an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied. See the License for the
 * specific language governing permissions and limitations under the License.
 *
 * SPDX-License-Identifier: Apache-2.0
 */
package org.hyperledger.besu.ethereum.core.ratem;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;

/**
 * Deterministic linear execution-time model used by calibrated RATEM ({@code ratem-cal}):
 *
 * <pre>
 * T_hat(tx) = intercept_ns_per_tx
 *           + alpha_cpu_ns_per_gas * cpuCost
 *           + alpha_read_ns * ioReadCost
 *           + alpha_write_ns * ioWriteCost
 *           + alpha_mem_ns_per_word * memoryCost
 * </pre>
 *
 * All coefficients are non-negative and fixed for the lifetime of the node, matching the epoch-wide
 * determinism requirement of R1.
 *
 * @param alphaCpuNsPerGas nanoseconds per gas-equivalent CPU unit
 * @param alphaReadNs nanoseconds per state read
 * @param alphaWriteNs nanoseconds per state write
 * @param alphaMemNsPerWord nanoseconds per 32-byte EVM memory word
 * @param interceptNsPerTx fixed per-transaction overhead in nanoseconds
 * @param timeBudgetMs block execution time budget on the leader in milliseconds
 */
public record RatemTimeModel(
    double alphaCpuNsPerGas,
    double alphaReadNs,
    double alphaWriteNs,
    double alphaMemNsPerWord,
    double interceptNsPerTx,
    long timeBudgetMs) {

  /** Default calibrated block time budget: θ·τ_0/χ = 0.8 · 4000 / 2 = 1600 ms. */
  public static final long DEFAULT_TIME_BUDGET_MS = 1600L;

  private static final ObjectMapper OBJECT_MAPPER = new ObjectMapper();

  /**
   * Validates the calibrated time model parameters.
   *
   * @param alphaCpuNsPerGas nanoseconds per CPU unit
   * @param alphaReadNs nanoseconds per state read
   * @param alphaWriteNs nanoseconds per state write
   * @param alphaMemNsPerWord nanoseconds per memory word
   * @param interceptNsPerTx fixed per-transaction overhead in nanoseconds
   * @param timeBudgetMs block time budget in milliseconds
   */
  public RatemTimeModel(
      final double alphaCpuNsPerGas,
      final double alphaReadNs,
      final double alphaWriteNs,
      final double alphaMemNsPerWord,
      final double interceptNsPerTx,
      final long timeBudgetMs) {
    requireNonNegativeFinite("alpha_cpu_ns_per_gas", alphaCpuNsPerGas);
    requireNonNegativeFinite("alpha_read_ns", alphaReadNs);
    requireNonNegativeFinite("alpha_write_ns", alphaWriteNs);
    requireNonNegativeFinite("alpha_mem_ns_per_word", alphaMemNsPerWord);
    requireNonNegativeFinite("intercept_ns_per_tx", interceptNsPerTx);
    if (timeBudgetMs <= 0) {
      throw new IllegalArgumentException("RATEM time budget must be positive, got " + timeBudgetMs);
    }
    this.alphaCpuNsPerGas = alphaCpuNsPerGas;
    this.alphaReadNs = alphaReadNs;
    this.alphaWriteNs = alphaWriteNs;
    this.alphaMemNsPerWord = alphaMemNsPerWord;
    this.interceptNsPerTx = interceptNsPerTx;
    this.timeBudgetMs = timeBudgetMs;
  }

  /**
   * Loads a calibrated time model from a JSON file produced by {@code calibrate_alpha.py}.
   *
   * @param alphaFile path to the JSON file containing the five calibrated coefficients
   * @param timeBudgetMs block time budget in milliseconds
   * @return the loaded time model
   */
  public static RatemTimeModel fromJsonFile(final Path alphaFile, final long timeBudgetMs) {
    if (alphaFile == null) {
      throw new IllegalArgumentException("RATEM alpha file must not be null");
    }
    if (!Files.isRegularFile(alphaFile)) {
      throw new IllegalArgumentException("RATEM alpha file does not exist: " + alphaFile);
    }
    final JsonNode root;
    try {
      root = OBJECT_MAPPER.readTree(alphaFile.toFile());
    } catch (final IOException e) {
      throw new IllegalArgumentException(
          "Failed to parse RATEM alpha file " + alphaFile + ": " + e.getMessage(), e);
    }
    if (root == null || !root.isObject()) {
      throw new IllegalArgumentException(
          "RATEM alpha file must contain a JSON object: " + alphaFile);
    }
    return new RatemTimeModel(
        readRequiredDouble(root, "alpha_cpu_ns_per_gas", alphaFile),
        readRequiredDouble(root, "alpha_read_ns", alphaFile),
        readRequiredDouble(root, "alpha_write_ns", alphaFile),
        readRequiredDouble(root, "alpha_mem_ns_per_word", alphaFile),
        readRequiredDouble(root, "intercept_ns_per_tx", alphaFile),
        timeBudgetMs);
  }

  /**
   * Estimates the execution time of a single transaction, in nanoseconds.
   *
   * @param resources the transaction's resource vector
   * @return estimated execution time in nanoseconds
   */
  public double estimateTxTimeNs(final ResourceVector resources) {
    return interceptNsPerTx
        + alphaCpuNsPerGas * resources.cpuCost()
        + alphaReadNs * resources.ioReadCost()
        + alphaWriteNs * resources.ioWriteCost()
        + alphaMemNsPerWord * resources.memoryCost();
  }

  /**
   * Returns the block time budget in nanoseconds.
   *
   * @return time budget in nanoseconds
   */
  public double timeBudgetNs() {
    return timeBudgetMs * 1_000_000.0;
  }

  /**
   * Returns the normalized resource weight {@code T_hat(tx) / T_budget} for candidate scoring.
   *
   * @param resources the transaction's resource vector
   * @return normalized weight relative to the block time budget
   */
  public double normalizedWeight(final ResourceVector resources) {
    return estimateTxTimeNs(resources) / timeBudgetNs();
  }

  /**
   * Formats a compact summary of the model for startup logging.
   *
   * @return formatted summary
   */
  public String toSummaryString() {
    return String.format(
        Locale.ROOT,
        "budget=%dms, alpha_cpu=%.3f ns/gas, alpha_read=%.1f ns, alpha_write=%.1f ns, alpha_mem=%.3f ns/word, intercept=%.1f ns/tx",
        timeBudgetMs,
        alphaCpuNsPerGas,
        alphaReadNs,
        alphaWriteNs,
        alphaMemNsPerWord,
        interceptNsPerTx);
  }

  private static double readRequiredDouble(
      final JsonNode root, final String field, final Path alphaFile) {
    final JsonNode node = root.get(field);
    if (node == null || !node.isNumber()) {
      throw new IllegalArgumentException(
          "Missing or non-numeric field '" + field + "' in RATEM alpha file " + alphaFile);
    }
    return node.asDouble();
  }

  private static void requireNonNegativeFinite(final String name, final double value) {
    if (!(value >= 0.0) || Double.isInfinite(value)) {
      throw new IllegalArgumentException(
          "RATEM coefficient '" + name + "' must be a non-negative finite number, got " + value);
    }
  }
}
