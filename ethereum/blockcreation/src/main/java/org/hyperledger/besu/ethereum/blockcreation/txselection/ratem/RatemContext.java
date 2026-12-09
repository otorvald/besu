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

import org.hyperledger.besu.ethereum.core.ratem.RatemConfiguration;

import java.time.Clock;

/**
 * Node-wide RATEM components shared by all the block creators. Its presence enables the RATEM
 * transaction selection, so it is only provided to the consensus mechanisms that support it (QBFT).
 *
 * @param configuration the RATEM configuration, must be enabled
 * @param metrics the RATEM metrics
 * @param clock the clock used to compute how long transactions waited in the pool
 * @param profiles the resource profiles learned from the executed transactions
 */
public record RatemContext(
    RatemConfiguration configuration,
    RatemMetrics metrics,
    Clock clock,
    RatemResourceProfiles profiles) {

  /**
   * Creates a context with no learned profile yet.
   *
   * @param configuration the RATEM configuration
   * @param metrics the RATEM metrics
   * @param clock the clock
   */
  public RatemContext(
      final RatemConfiguration configuration, final RatemMetrics metrics, final Clock clock) {
    this(configuration, metrics, clock, new RatemResourceProfiles());
  }

  /**
   * Validates the context.
   *
   * @param configuration the RATEM configuration
   * @param metrics the RATEM metrics
   * @param clock the clock
   * @param profiles the learned resource profiles
   */
  public RatemContext(
      final RatemConfiguration configuration,
      final RatemMetrics metrics,
      final Clock clock,
      final RatemResourceProfiles profiles) {
    if (!configuration.isActive()) {
      throw new IllegalArgumentException(
          "RATEM context requires an enabled or measure-only configuration");
    }
    this.configuration = configuration;
    this.metrics = metrics;
    this.clock = clock;
    this.profiles = profiles;
  }
}
