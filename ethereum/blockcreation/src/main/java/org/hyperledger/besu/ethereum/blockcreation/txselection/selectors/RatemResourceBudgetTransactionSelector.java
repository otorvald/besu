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
package org.hyperledger.besu.ethereum.blockcreation.txselection.selectors;

import org.hyperledger.besu.ethereum.blockcreation.txselection.BlockSelectionContext;
import org.hyperledger.besu.ethereum.blockcreation.txselection.TransactionEvaluationContext;
import org.hyperledger.besu.ethereum.blockcreation.txselection.ratem.RatemCandidateOrdering;
import org.hyperledger.besu.ethereum.blockcreation.txselection.ratem.RatemContext;
import org.hyperledger.besu.ethereum.blockcreation.txselection.ratem.RatemResourceTracer;
import org.hyperledger.besu.ethereum.blockcreation.txselection.ratem.RatemSelectionResult;
import org.hyperledger.besu.ethereum.core.ratem.RatemConfiguration;
import org.hyperledger.besu.ethereum.core.ratem.ResourceVector;
import org.hyperledger.besu.ethereum.eth.transactions.PendingTransaction;
import org.hyperledger.besu.ethereum.eth.transactions.ratem.TransactionResourceEstimator;
import org.hyperledger.besu.ethereum.processing.TransactionProcessingResult;
import org.hyperledger.besu.plugin.data.TransactionSelectionResult;
import org.hyperledger.besu.plugin.services.txselection.SelectorsStateManager;

import java.util.Optional;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

/**
 * RATEM selector that enforces the multidimensional resource budget of the block (CPU, I/O read,
 * I/O write, memory). The working state is the cumulative resource vector of the selected
 * transactions, as measured by {@link RatemResourceTracer} during their execution.
 *
 * <p>Before the execution, the best known estimate (the profile learned from previous executions of
 * the same method, or the static estimate) is used to skip the transactions that cannot fit,
 * without paying for their execution. After the execution, the measured resources are learned and
 * checked against the remaining budget, so the budget is a hard limit even when the estimate is
 * wrong.
 *
 * <p>A transaction that does not fit the remaining budget is deferred, not removed nor penalized,
 * and the selection continues with the next candidates, until not even a simple transfer fits or
 * the max number of consecutive deferred transactions is reached. A transaction that exceeds the
 * whole block budget is only allowed as the first one of the block, so it cannot starve forever.
 */
public class RatemResourceBudgetTransactionSelector
    extends AbstractStatefulTransactionSelector<ResourceVector> {
  private static final Logger LOG =
      LoggerFactory.getLogger(RatemResourceBudgetTransactionSelector.class);

  private final RatemContext ratemContext;
  private final RatemResourceTracer resourceTracer;
  private final RatemConfiguration configuration;
  private final ResourceVector budget;
  private final long selectionStartMillis;
  private int consecutiveDeferred = 0;
  private int totalDeferred = 0;

  public RatemResourceBudgetTransactionSelector(
      final BlockSelectionContext context,
      final SelectorsStateManager selectorsStateManager,
      final RatemContext ratemContext,
      final RatemResourceTracer resourceTracer,
      final long selectionStartMillis) {
    super(context, selectorsStateManager, ResourceVector.ZERO, vector -> vector);
    this.ratemContext = ratemContext;
    this.resourceTracer = resourceTracer;
    this.configuration = ratemContext.configuration();
    this.budget = configuration.blockBudget();
    this.selectionStartMillis = selectionStartMillis;
  }

  @Override
  public TransactionSelectionResult evaluateTransactionPreProcessing(
      final TransactionEvaluationContext evaluationContext) {
    final ResourceVector used = getWorkingState();
    final ResourceVector txResources = estimateOf(evaluationContext);

    if (used.canFit(txResources, budget)) {
      return TransactionSelectionResult.SELECTED;
    }

    if (used.equals(ResourceVector.ZERO)) {
      LOG.atDebug()
          .setMessage("Transaction {} with resources {} exceeds the whole block budget {}")
          .addArgument(evaluationContext.getPendingTransaction()::toTraceLog)
          .addArgument(txResources)
          .addArgument(budget)
          .log();
      return TransactionSelectionResult.SELECTED;
    }

    return defer(evaluationContext, txResources, used);
  }

  @Override
  public TransactionSelectionResult evaluateTransactionPostProcessing(
      final TransactionEvaluationContext evaluationContext,
      final TransactionProcessingResult processingResult) {
    final ResourceVector used = getWorkingState();
    final Optional<ResourceVector> measured =
        resourceTracer.measuredResources(evaluationContext.getTransaction());
    measured.ifPresent(
        resources -> ratemContext.profiles().learn(evaluationContext.getTransaction(), resources));
    // without a trace (e.g. execution not done by the EVM) fall back to the estimate
    final ResourceVector txResources = measured.orElseGet(() -> estimateOf(evaluationContext));

    if (!used.canFit(txResources, budget) && !used.equals(ResourceVector.ZERO)) {
      // the estimate was too optimistic: the tx is rolled back and stays in the pool
      return defer(evaluationContext, txResources, used);
    }
    setWorkingState(used.add(txResources));
    return TransactionSelectionResult.SELECTED;
  }

  private TransactionSelectionResult defer(
      final TransactionEvaluationContext evaluationContext,
      final ResourceVector txResources,
      final ResourceVector used) {
    consecutiveDeferred++;
    totalDeferred++;
    ratemContext.metrics().incrementDeferred();

    LOG.atTrace()
        .setMessage(
            "Transaction {} deferred, resources {} do not fit the remaining block budget, used {}")
        .addArgument(evaluationContext.getPendingTransaction()::toTraceLog)
        .addArgument(txResources)
        .addArgument(() -> used.toUtilizationString(budget))
        .log();

    if (!used.canFit(TransactionResourceEstimator.SIMPLE_TRANSFER, budget)) {
      return RatemSelectionResult.BLOCK_RESOURCES_FULL;
    }
    if (consecutiveDeferred >= configuration.maxSkippedTransactions()) {
      return RatemSelectionResult.MAX_SKIPPED_REACHED;
    }
    return RatemSelectionResult.RESOURCE_BUDGET_EXCEEDED;
  }

  @Override
  public void onTransactionSelected(
      final TransactionEvaluationContext evaluationContext,
      final TransactionProcessingResult processingResult) {
    consecutiveDeferred = 0;
    final double agingMultiplier =
        RatemCandidateOrdering.agingMultiplier(
            evaluationContext.getPendingTransaction().getAddedAt(),
            selectionStartMillis,
            configuration);
    if (agingMultiplier >= RatemCandidateOrdering.AGING_BOOST_THRESHOLD) {
      ratemContext.metrics().incrementAgingBoost();
    }
  }

  /**
   * Returns the resources used by the transactions selected so far.
   *
   * @return the cumulative resource vector of the block
   */
  public ResourceVector getUsedResources() {
    return getWorkingState();
  }

  /**
   * Returns the number of transactions deferred to a next block.
   *
   * @return the number of deferred transactions
   */
  public int getDeferredCount() {
    return totalDeferred;
  }

  private ResourceVector estimateOf(final TransactionEvaluationContext evaluationContext) {
    // pending txs coming from plugins could be other implementations without a cached estimate
    if (evaluationContext.getPendingTransaction() instanceof PendingTransaction pendingTx) {
      return ratemContext.profiles().estimate(pendingTx);
    }
    return ratemContext.profiles().estimate(evaluationContext.getTransaction());
  }
}
