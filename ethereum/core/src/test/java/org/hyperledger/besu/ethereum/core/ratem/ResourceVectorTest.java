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

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import org.junit.jupiter.api.Test;

public class ResourceVectorTest {
  private static final ResourceVector BUDGET = new ResourceVector(100, 100, 10, 1000);

  @Test
  public void addSumsEveryDimension() {
    assertThat(new ResourceVector(1, 2, 3, 4).add(new ResourceVector(10, 20, 30, 40)))
        .isEqualTo(new ResourceVector(11, 22, 33, 44));
    assertThat(ResourceVector.ZERO.add(BUDGET)).isEqualTo(BUDGET);
  }

  @Test
  public void addSaturatesInsteadOfOverflowing() {
    final ResourceVector huge = new ResourceVector(Long.MAX_VALUE, 0, 0, 0);
    assertThat(huge.add(huge).cpuCost()).isEqualTo(Long.MAX_VALUE);
  }

  @Test
  public void canFitOnlyIfNoDimensionExceedsTheBudget() {
    final ResourceVector used = new ResourceVector(50, 50, 8, 500);
    assertThat(used.canFit(new ResourceVector(50, 50, 2, 500), BUDGET)).isTrue();
    // free gas and CPU, but the I/O write quota is exhausted
    assertThat(used.canFit(new ResourceVector(1, 1, 3, 1), BUDGET)).isFalse();
    assertThat(used.canFit(new ResourceVector(51, 0, 0, 0), BUDGET)).isFalse();
    assertThat(used.canFit(new ResourceVector(0, 0, 0, 501), BUDGET)).isFalse();
  }

  @Test
  public void normalizedWeightIsTheSumOfTheRatiosToTheBudget() {
    assertThat(new ResourceVector(50, 25, 10, 0).normalizedWeight(BUDGET)).isEqualTo(1.75);
    assertThat(ResourceVector.ZERO.normalizedWeight(BUDGET)).isZero();
  }

  @Test
  public void negativeCostsAreRejected() {
    assertThatThrownBy(() -> new ResourceVector(0, -1, 0, 0))
        .isInstanceOf(IllegalArgumentException.class);
  }
}
