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
package org.hyperledger.besu.ethereum.blockcreation.txselection.ratem;

import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.metrics.BesuMetricCategory;
import org.hyperledger.besu.plugin.services.MetricsSystem;
import org.hyperledger.besu.plugin.services.metrics.Counter;
import org.hyperledger.besu.plugin.services.metrics.LabelledSuppliedMetric;
import org.hyperledger.besu.plugin.services.metrics.OperationTimer;

import java.util.concurrent.atomic.AtomicReference;

/**
 * Prometheus metrics of the RATEM transaction selection. Must be created once per node, since the
 * metrics are registered on creation.
 */
public class RatemMetrics {

  private final OperationTimer selectionDurationTimer;
  private final Counter deferredTransactionsCounter;
  private final Counter agingBoostCounter;
  private final AtomicReference<double[]> lastBlockUtilization =
      new AtomicReference<>(new double[ResourceVector.DIMENSIONS]);

  /**
   * Creates and registers the RATEM metrics.
   *
   * @param metricsSystem the metrics system
   */
  public RatemMetrics(final MetricsSystem metricsSystem) {
    selectionDurationTimer =
        metricsSystem.createSimpleTimer(
            BesuMetricCategory.RATEM,
            "block_selection_duration_seconds",
            "Time spent by RATEM selecting the transactions of a block");

    final LabelledSuppliedMetric utilizationGauge =
        metricsSystem.createLabelledSuppliedGauge(
            BesuMetricCategory.RATEM,
            "block_resource_utilization",
            "Resources used by the last built block, as a fraction of the block budget",
            "dimension");
    for (int i = 0; i < ResourceVector.DIMENSIONS; i++) {
      final int dimension = i;
      utilizationGauge.labels(
          () -> lastBlockUtilization.get()[dimension],
          ResourceVector.DIMENSION_NAMES.get(dimension));
    }

    deferredTransactionsCounter =
        metricsSystem.createCounter(
            BesuMetricCategory.RATEM,
            "transactions_deferred",
            "Number of transactions deferred to a next block since they exceed the remaining resource budget");

    agingBoostCounter =
        metricsSystem.createCounter(
            BesuMetricCategory.RATEM,
            "aging_boost_applied",
            "Number of selected transactions whose priority was significantly raised by aging");
  }

  /**
   * Starts timing a block selection.
   *
   * @return the timing context to stop
   */
  public OperationTimer.TimingContext startSelectionTimer() {
    return selectionDurationTimer.startTimer();
  }

  /** Records that a transaction was deferred because of the resource budget. */
  public void incrementDeferred() {
    deferredTransactionsCounter.inc();
  }

  /** Records that a transaction boosted by aging was selected. */
  public void incrementAgingBoost() {
    agingBoostCounter.inc();
  }

  /**
   * Records the resources used by the last built block.
   *
   * @param used the cumulative resources of the block
   * @param budget the block budget
   */
  public void recordBlockUtilization(final ResourceVector used, final ResourceVector budget) {
    final double[] utilization = new double[ResourceVector.DIMENSIONS];
    for (int i = 0; i < ResourceVector.DIMENSIONS; i++) {
      utilization[i] = (double) used.get(i) / budget.get(i);
    }
    lastBlockUtilization.set(utilization);
  }
}
