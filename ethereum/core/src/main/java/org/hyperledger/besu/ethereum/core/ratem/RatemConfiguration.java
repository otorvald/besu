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

import java.nio.file.Path;
import java.util.Optional;

/**
 * Configuration of RATEM (Resource-Aware Transaction Evaluation Framework), the experimental
 * resource-aware transaction selection for QBFT block building.
 *
 * @param enabled whether RATEM selection (scoring + budget enforcement) is enabled
 * @param blockBudget the per-block resource budget, every coordinate must be positive
 * @param agingFactorAlpha the aging factor α, priority grows by α per second of waiting time
 * @param maxSkippedTransactions max number of consecutive transactions deferred due to the resource
 *     budget, before the block is considered complete
 * @param maxAgingMultiplier upper bound of the aging multiplier {@code 1 + α·Δt}, so that very old
 *     transactions cannot completely override the fee market
 * @param measureOnly when true (and {@code enabled} is false), only the resource tracer is attached
 *     to log per-block resource vectors without reordering candidates or enforcing any budget
 * @param timeModel optional calibrated linear time model ({@code ratem-cal} mode); when present
 *     with {@code enabled=true}, block capacity is bounded by estimated execution time
 * @param alphaFile optional path to the JSON file from which {@code timeModel} was loaded
 */
public record RatemConfiguration(
    boolean enabled,
    ResourceVector blockBudget,
    double agingFactorAlpha,
    int maxSkippedTransactions,
    double maxAgingMultiplier,
    boolean measureOnly,
    Optional<RatemTimeModel> timeModel,
    Optional<Path> alphaFile) {

  /** Default CPU budget, gas-equivalent of computation per block. */
  public static final long DEFAULT_MAX_CPU = 30_000_000L;

  /** Default state reads budget per block. */
  public static final long DEFAULT_MAX_IO_READ = 15_000L;

  /** Default state writes budget per block. */
  public static final long DEFAULT_MAX_IO_WRITE = 4_000L;

  /** Default memory budget per block, in 32-byte words (128 MiB). */
  public static final long DEFAULT_MAX_MEMORY = 4_194_304L;

  /** Default aging factor α. */
  public static final double DEFAULT_AGING_FACTOR_ALPHA = 0.15;

  /** Default max number of consecutive deferred transactions. */
  public static final int DEFAULT_MAX_SKIPPED_TRANSACTIONS = 256;

  /** Default upper bound of the aging multiplier. */
  public static final double DEFAULT_MAX_AGING_MULTIPLIER = 10.0;

  /** Default block budget. */
  public static final ResourceVector DEFAULT_BLOCK_BUDGET =
      new ResourceVector(
          DEFAULT_MAX_CPU, DEFAULT_MAX_IO_READ, DEFAULT_MAX_IO_WRITE, DEFAULT_MAX_MEMORY);

  /** RATEM disabled, the vanilla transaction selection is used. */
  public static final RatemConfiguration DISABLED =
      new RatemConfiguration(
          false,
          DEFAULT_BLOCK_BUDGET,
          DEFAULT_AGING_FACTOR_ALPHA,
          DEFAULT_MAX_SKIPPED_TRANSACTIONS,
          DEFAULT_MAX_AGING_MULTIPLIER,
          false,
          Optional.empty(),
          Optional.empty());

  /** Passive measurement mode: traces block resource vectors without affecting vanilla selection. */
  public static final RatemConfiguration MEASURE_ONLY =
      new RatemConfiguration(
          false,
          DEFAULT_BLOCK_BUDGET,
          DEFAULT_AGING_FACTOR_ALPHA,
          DEFAULT_MAX_SKIPPED_TRANSACTIONS,
          DEFAULT_MAX_AGING_MULTIPLIER,
          true,
          Optional.empty(),
          Optional.empty());

  /**
   * Validates the configuration.
   *
   * @param enabled whether RATEM selection is enabled
   * @param blockBudget the per-block resource budget
   * @param agingFactorAlpha the aging factor α
   * @param maxSkippedTransactions max number of consecutive deferred transactions
   * @param maxAgingMultiplier upper bound of the aging multiplier
   * @param measureOnly whether passive measure-only mode is enabled
   * @param timeModel optional calibrated time model
   * @param alphaFile optional path to the alpha JSON file
   */
  public RatemConfiguration(
      final boolean enabled,
      final ResourceVector blockBudget,
      final double agingFactorAlpha,
      final int maxSkippedTransactions,
      final double maxAgingMultiplier,
      final boolean measureOnly,
      final Optional<RatemTimeModel> timeModel,
      final Optional<Path> alphaFile) {
    for (int i = 0; i < ResourceVector.DIMENSIONS; i++) {
      if (blockBudget.get(i) <= 0) {
        throw new IllegalArgumentException(
            "RATEM budget for " + ResourceVector.DIMENSION_NAMES.get(i) + " must be positive");
      }
    }
    if (!(agingFactorAlpha >= 0) || Double.isInfinite(agingFactorAlpha)) {
      throw new IllegalArgumentException("RATEM aging factor must be a non-negative number");
    }
    if (maxSkippedTransactions <= 0) {
      throw new IllegalArgumentException("RATEM max skipped transactions must be positive");
    }
    if (!(maxAgingMultiplier >= 1.0)) {
      throw new IllegalArgumentException("RATEM max aging multiplier must be at least 1");
    }
    if (enabled && measureOnly) {
      throw new IllegalArgumentException("RATEM cannot be both enabled and measure-only");
    }
    this.enabled = enabled;
    this.blockBudget = blockBudget;
    this.agingFactorAlpha = agingFactorAlpha;
    this.maxSkippedTransactions = maxSkippedTransactions;
    this.maxAgingMultiplier = maxAgingMultiplier;
    this.measureOnly = measureOnly;
    this.timeModel = timeModel != null ? timeModel : Optional.empty();
    this.alphaFile = alphaFile != null ? alphaFile : Optional.empty();
  }

  /**
   * Backward-compatible 5-argument constructor for multidimensional budget configurations.
   *
   * @param enabled whether RATEM is enabled
   * @param blockBudget the per-block resource budget
   * @param agingFactorAlpha the aging factor α
   * @param maxSkippedTransactions max number of consecutive deferred transactions
   * @param maxAgingMultiplier upper bound of the aging multiplier
   */
  public RatemConfiguration(
      final boolean enabled,
      final ResourceVector blockBudget,
      final double agingFactorAlpha,
      final int maxSkippedTransactions,
      final double maxAgingMultiplier) {
    this(
        enabled,
        blockBudget,
        agingFactorAlpha,
        maxSkippedTransactions,
        maxAgingMultiplier,
        false,
        Optional.empty(),
        Optional.empty());
  }

  /**
   * Creates an enabled configuration with the default aging multiplier cap.
   *
   * @param blockBudget the per-block resource budget
   * @param agingFactorAlpha the aging factor α
   * @param maxSkippedTransactions max number of consecutive deferred transactions
   * @return the configuration
   */
  public static RatemConfiguration enabled(
      final ResourceVector blockBudget,
      final double agingFactorAlpha,
      final int maxSkippedTransactions) {
    return new RatemConfiguration(
        true,
        blockBudget,
        agingFactorAlpha,
        maxSkippedTransactions,
        DEFAULT_MAX_AGING_MULTIPLIER,
        false,
        Optional.empty(),
        Optional.empty());
  }

  /**
   * Creates an enabled configuration in calibrated time-budget mode ({@code ratem-cal}).
   *
   * @param blockBudget fallback multidimensional budget (for utilization logging)
   * @param agingFactorAlpha the aging factor α
   * @param maxSkippedTransactions max number of consecutive deferred transactions
   * @param timeModel calibrated execution-time model and time budget
   * @param alphaFile optional path to the alpha file
   * @return the configuration
   */
  public static RatemConfiguration calibrated(
      final ResourceVector blockBudget,
      final double agingFactorAlpha,
      final int maxSkippedTransactions,
      final RatemTimeModel timeModel,
      final Optional<Path> alphaFile) {
    if (timeModel == null) {
      throw new IllegalArgumentException("RATEM calibrated mode requires a time model");
    }
    return new RatemConfiguration(
        true,
        blockBudget,
        agingFactorAlpha,
        maxSkippedTransactions,
        DEFAULT_MAX_AGING_MULTIPLIER,
        false,
        Optional.of(timeModel),
        alphaFile);
  }

  /**
   * Returns true if either full RATEM selection or passive measure-only tracing is active.
   *
   * @return true when a {@code RatemContext} should be attached to QBFT block creators
   */
  public boolean isActive() {
    return enabled || measureOnly;
  }

  /**
   * Returns true when running in calibrated time-budget mode ({@code ratem-cal}).
   *
   * @return true if enabled with a calibrated time model
   */
  public boolean isCalibratedTimeMode() {
    return enabled && timeModel.isPresent();
  }
}
