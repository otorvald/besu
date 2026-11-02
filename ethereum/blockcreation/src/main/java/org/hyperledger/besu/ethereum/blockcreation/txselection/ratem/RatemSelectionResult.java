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

import org.hyperledger.besu.plugin.data.TransactionSelectionResult;

/**
 * Selection results specific to RATEM. None of them removes or penalizes the transaction in the
 * pool: a deferred transaction is valid and must be included in a following block.
 */
public final class RatemSelectionResult extends TransactionSelectionResult {

  private enum RatemStatus implements Status {
    RATEM_BUDGET_EXCEEDED(false),
    RATEM_BLOCK_RESOURCES_FULL(true),
    RATEM_MAX_SKIPPED_REACHED(true);

    private final boolean stop;

    RatemStatus(final boolean stop) {
      this.stop = stop;
    }

    @Override
    public boolean stop() {
      return stop;
    }

    @Override
    public boolean discard() {
      return false;
    }

    @Override
    public boolean penalize() {
      return false;
    }
  }

  /** The transaction does not fit the remaining resource budget, try the next candidate. */
  public static final TransactionSelectionResult RESOURCE_BUDGET_EXCEEDED =
      new RatemSelectionResult(RatemStatus.RATEM_BUDGET_EXCEEDED);

  /** Not even the cheapest transaction fits the remaining resource budget, stop the selection. */
  public static final TransactionSelectionResult BLOCK_RESOURCES_FULL =
      new RatemSelectionResult(RatemStatus.RATEM_BLOCK_RESOURCES_FULL);

  /** Too many consecutive transactions were deferred, stop the selection. */
  public static final TransactionSelectionResult MAX_SKIPPED_REACHED =
      new RatemSelectionResult(RatemStatus.RATEM_MAX_SKIPPED_REACHED);

  private RatemSelectionResult(final Status status) {
    super(status);
  }
}
