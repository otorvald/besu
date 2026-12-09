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
import static org.assertj.core.api.Assertions.within;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Optional;

import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;

public class RatemTimeModelTest {

  @Test
  public void estimatesTransactionTimeLinearlyAndComputesNormalizedWeight() {
    final RatemTimeModel model = new RatemTimeModel(10.0, 5_000.0, 200_000.0, 2.0, 50_000.0, 1600L);
    final ResourceVector rv = new ResourceVector(21_000L, 4L, 10L, 100L);

    // 50_000 + 10*21_000 + 5_000*4 + 200_000*10 + 2*100 = 2_280_200 ns
    assertThat(model.estimateTxTimeNs(rv)).isCloseTo(2_280_200.0, within(1e-6));
    assertThat(model.timeBudgetNs()).isCloseTo(1_600_000_000.0, within(1e-6));
    assertThat(model.normalizedWeight(rv)).isCloseTo(2_280_200.0 / 1_600_000_000.0, within(1e-9));
  }

  @Test
  public void loadsFromValidJsonFile(@TempDir final Path tempDir) throws IOException {
    final Path alphaFile = tempDir.resolve("alpha.json");
    Files.writeString(
        alphaFile,
        """
        {
          "alpha_cpu_ns_per_gas": 12.5,
          "alpha_read_ns": 3000.0,
          "alpha_write_ns": 150000.0,
          "alpha_mem_ns_per_word": 0.5,
          "intercept_ns_per_tx": 25000.0,
          "r2_train": 0.94
        }
        """);

    final RatemTimeModel model = RatemTimeModel.fromJsonFile(alphaFile, 1600L);
    assertThat(model.alphaCpuNsPerGas()).isEqualTo(12.5);
    assertThat(model.alphaReadNs()).isEqualTo(3000.0);
    assertThat(model.alphaWriteNs()).isEqualTo(150000.0);
    assertThat(model.alphaMemNsPerWord()).isEqualTo(0.5);
    assertThat(model.interceptNsPerTx()).isEqualTo(25000.0);
    assertThat(model.timeBudgetMs()).isEqualTo(1600L);

    final RatemConfiguration config =
        RatemConfiguration.calibrated(
            RatemConfiguration.DEFAULT_BLOCK_BUDGET, 0.15, 256, model, Optional.of(alphaFile));
    assertThat(config.isActive()).isTrue();
    assertThat(config.isCalibratedTimeMode()).isTrue();
    assertThat(config.measureOnly()).isFalse();
  }

  @Test
  public void rejectsMissingFileOrMissingOrNegativeFields(@TempDir final Path tempDir)
      throws IOException {
    assertThatThrownBy(() -> RatemTimeModel.fromJsonFile(tempDir.resolve("missing.json"), 1600L))
        .isInstanceOf(IllegalArgumentException.class)
        .hasMessageContaining("does not exist");

    final Path incomplete = tempDir.resolve("incomplete.json");
    Files.writeString(incomplete, "{\"alpha_cpu_ns_per_gas\": 1.0}");
    assertThatThrownBy(() -> RatemTimeModel.fromJsonFile(incomplete, 1600L))
        .isInstanceOf(IllegalArgumentException.class)
        .hasMessageContaining("alpha_read_ns");

    final Path negative = tempDir.resolve("negative.json");
    Files.writeString(
        negative,
        """
        {
          "alpha_cpu_ns_per_gas": -1.0,
          "alpha_read_ns": 0.0,
          "alpha_write_ns": 0.0,
          "alpha_mem_ns_per_word": 0.0,
          "intercept_ns_per_tx": 0.0
        }
        """);
    assertThatThrownBy(() -> RatemTimeModel.fromJsonFile(negative, 1600L))
        .isInstanceOf(IllegalArgumentException.class)
        .hasMessageContaining("non-negative");

    assertThatThrownBy(() -> new RatemTimeModel(0, 0, 0, 0, 0, 0))
        .isInstanceOf(IllegalArgumentException.class)
        .hasMessageContaining("positive");
  }

  @Test
  public void measureOnlyConfigurationIsActiveButNotEnabled() {
    assertThat(RatemConfiguration.MEASURE_ONLY.enabled()).isFalse();
    assertThat(RatemConfiguration.MEASURE_ONLY.measureOnly()).isTrue();
    assertThat(RatemConfiguration.MEASURE_ONLY.isActive()).isTrue();
    assertThat(RatemConfiguration.MEASURE_ONLY.isCalibratedTimeMode()).isFalse();
    assertThat(RatemConfiguration.DISABLED.isActive()).isFalse();
  }
}
