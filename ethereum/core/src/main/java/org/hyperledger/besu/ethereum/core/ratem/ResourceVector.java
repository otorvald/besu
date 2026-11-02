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

import java.util.List;

/**
 * Immutable multidimensional estimate of the resources a transaction (or a whole block) consumes,
 * used by RATEM (Resource-Aware Transaction Evaluation Framework) during block building.
 *
 * <p>Units:
 *
 * <ul>
 *   <li>{@code cpuCost}: gas-equivalent of pure computation (opcodes, precompiles)
 *   <li>{@code ioReadCost}: number of state reads (accounts, code, storage slots)
 *   <li>{@code ioWriteCost}: number of state writes (accounts, storage slots, code, logs)
 *   <li>{@code memoryCost}: EVM memory expansion, in 32-byte words
 * </ul>
 *
 * All arithmetic saturates at {@link Long#MAX_VALUE} so that pessimistic estimates can never
 * overflow into negative values.
 *
 * @param cpuCost the computational cost
 * @param ioReadCost the state read cost
 * @param ioWriteCost the state write cost
 * @param memoryCost the memory expansion cost
 */
public record ResourceVector(long cpuCost, long ioReadCost, long ioWriteCost, long memoryCost) {

  /** The zero vector. */
  public static final ResourceVector ZERO = new ResourceVector(0, 0, 0, 0);

  /** Number of dimensions of the vector. */
  public static final int DIMENSIONS = 4;

  /** Metric label of each dimension, in the same order as {@link #get(int)}. */
  public static final List<String> DIMENSION_NAMES =
      List.of("cpu", "io_read", "io_write", "memory");

  /**
   * Creates a resource vector.
   *
   * @param cpuCost the computational cost
   * @param ioReadCost the state read cost
   * @param ioWriteCost the state write cost
   * @param memoryCost the memory expansion cost
   */
  public ResourceVector(
      final long cpuCost, final long ioReadCost, final long ioWriteCost, final long memoryCost) {
    if (cpuCost < 0 || ioReadCost < 0 || ioWriteCost < 0 || memoryCost < 0) {
      throw new IllegalArgumentException("Resource costs must be non-negative");
    }
    this.cpuCost = cpuCost;
    this.ioReadCost = ioReadCost;
    this.ioWriteCost = ioWriteCost;
    this.memoryCost = memoryCost;
  }

  /**
   * Returns the component-wise sum of this vector and the other one.
   *
   * @param other the vector to add
   * @return the sum vector
   */
  public ResourceVector add(final ResourceVector other) {
    return new ResourceVector(
        saturatedAdd(cpuCost, other.cpuCost),
        saturatedAdd(ioReadCost, other.ioReadCost),
        saturatedAdd(ioWriteCost, other.ioWriteCost),
        saturatedAdd(memoryCost, other.memoryCost));
  }

  /**
   * Checks if the candidate, added to this vector, stays within the budget for every dimension.
   *
   * @param candidate the vector to add
   * @param budgetLimit the budget limit
   * @return true only if no coordinate of the resulting sum exceeds the budget
   */
  public boolean canFit(final ResourceVector candidate, final ResourceVector budgetLimit) {
    return saturatedAdd(cpuCost, candidate.cpuCost) <= budgetLimit.cpuCost
        && saturatedAdd(ioReadCost, candidate.ioReadCost) <= budgetLimit.ioReadCost
        && saturatedAdd(ioWriteCost, candidate.ioWriteCost) <= budgetLimit.ioWriteCost
        && saturatedAdd(memoryCost, candidate.memoryCost) <= budgetLimit.memoryCost;
  }

  /**
   * Normalized resource weight {@code ω(R) = c/Cmax + r/Rmax + w/Wmax + m/Mmax}.
   *
   * @param budgetLimit the budget limit, every coordinate must be positive
   * @return the normalized weight
   */
  public double normalizedWeight(final ResourceVector budgetLimit) {
    return (double) cpuCost / budgetLimit.cpuCost
        + (double) ioReadCost / budgetLimit.ioReadCost
        + (double) ioWriteCost / budgetLimit.ioWriteCost
        + (double) memoryCost / budgetLimit.memoryCost;
  }

  /**
   * Returns the coordinate at the given index, following the order of {@link #DIMENSION_NAMES}.
   *
   * @param dimension the index of the dimension
   * @return the value of the coordinate
   */
  public long get(final int dimension) {
    return switch (dimension) {
      case 0 -> cpuCost;
      case 1 -> ioReadCost;
      case 2 -> ioWriteCost;
      case 3 -> memoryCost;
      default -> throw new IndexOutOfBoundsException("Invalid dimension " + dimension);
    };
  }

  /**
   * Formats the usage of this vector relative to the budget, for logging.
   *
   * @param budgetLimit the budget limit
   * @return a human-readable summary
   */
  public String toUtilizationString(final ResourceVector budgetLimit) {
    final StringBuilder sb = new StringBuilder("{");
    for (int i = 0; i < DIMENSIONS; i++) {
      if (i > 0) {
        sb.append(", ");
      }
      sb.append(DIMENSION_NAMES.get(i))
          .append('=')
          .append(get(i))
          .append('/')
          .append(budgetLimit.get(i))
          .append(String.format(" (%.1f%%)", 100.0 * get(i) / budgetLimit.get(i)));
    }
    return sb.append('}').toString();
  }

  private static long saturatedAdd(final long a, final long b) {
    final long sum = a + b;
    // both operands are non-negative, so overflow always shows up as a negative sum
    return sum < 0 ? Long.MAX_VALUE : sum;
  }
}
